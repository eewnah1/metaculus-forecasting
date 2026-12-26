import argparse
import logging
import math
import os
import re
from datetime import datetime, timezone

import requests

from forecasting_tools import MetaculusClient
from forecasting_tools.data_models.questions import (
    BinaryQuestion,
    DateQuestion,
    DiscreteQuestion,
    MultipleChoiceQuestion,
    NumericQuestion,
)

logger = logging.getLogger(__name__)

BINARY_PRIOR_YES = 0.35
MONTHS = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}
CORE_TOURNAMENT_SLUGS = {
    "market-pulse-26q4",
    "fall-futureeval-2026",
    "metaculus-cup-fall-2026",
    "ACX2026",
    "climate",
    "minibench",
    "33016",
}


def require_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} is required")
    return value


def clamp_probability(value: float) -> float:
    return min(0.999, max(0.001, value))


def month_index(year: int, month: int) -> int:
    return year * 12 + month - 1


def month_name_index(name: str) -> int | None:
    return MONTHS.get(name[:3].lower())


def median(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2


def standard_deviation(values: list[float]) -> float:
    if len(values) < 2:
        return 0.0
    average = sum(values) / len(values)
    return math.sqrt(sum((value - average) ** 2 for value in values) / (len(values) - 1))


def monthly_series(question) -> list[tuple[int, float]]:
    pattern = re.compile(
        r"\b(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?"
        r"(?:\s+(20\d{2}))?\s*(?:was|marked|=|:)?\s*(-?\d+(?:\.\d+)?)\s*%",
        re.IGNORECASE,
    )
    points = {}
    current_year = None
    previous_month = None
    for match in pattern.finditer(question.background_info or ""):
        month = month_name_index(match.group(1))
        if month is None:
            continue
        if match.group(2):
            current_year = int(match.group(2))
        elif current_year is not None and previous_month is not None and month < previous_month:
            current_year += 1
        previous_month = month
        if current_year is not None:
            points[month_index(current_year, month)] = float(match.group(3))
    return sorted(points.items())


def target_month_index(question) -> int | None:
    match = re.search(
        r"\b(January|February|March|April|May|June|July|August|September|October|November|December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)\.?\s+(20\d{2})\b",
        question.question_text or "",
        re.IGNORECASE,
    )
    if not match:
        return None
    month = month_name_index(match.group(1))
    return month_index(int(match.group(2)), month) if month else None


def monthly_series_forecast(question) -> tuple[float, float] | None:
    target_idx = target_month_index(question)
    series = [
        (idx, value)
        for idx, value in monthly_series(question)
        if target_idx is None or idx < target_idx
    ]
    if len(series) < 6:
        return None

    value_by_index = dict(series)
    latest_idx, latest_value = series[-1]
    forecast_idx = target_idx if target_idx is not None and target_idx > latest_idx else latest_idx + 1

    transition_deltas = [
        value_by_index[idx] - value_by_index[idx - 1]
        for idx in value_by_index
        if idx % 12 == forecast_idx % 12 and idx - 1 in value_by_index and idx < forecast_idx
    ]
    transition_delta = median(transition_deltas) or 0.0
    transition_prediction = latest_value + transition_delta

    seasonal_prediction = None
    previous_year_value = value_by_index.get(forecast_idx - 12)
    if previous_year_value is not None:
        yoy_deltas = [
            value - value_by_index[idx - 12]
            for idx, value in series
            if idx - 12 in value_by_index
        ][-6:]
        yoy_delta = median(yoy_deltas)
        if yoy_delta is not None:
            seasonal_prediction = previous_year_value + yoy_delta

    if seasonal_prediction is None:
        prediction = transition_prediction
    else:
        prediction = 0.55 * transition_prediction + 0.45 * seasonal_prediction

    deltas = [after - before for (_, before), (_, after) in zip(series, series[1:])]
    volatility = standard_deviation(deltas)
    range_width = max(question.upper_bound - question.lower_bound, 1e-9)
    sigma = max(0.04 * range_width, min(0.16 * range_width, 0.65 * volatility))
    return prediction, sigma


def normal_cdf(value: float, mean: float, sigma: float) -> float:
    return 0.5 * (1 + math.erf((value - mean) / (sigma * math.sqrt(2))))


def numeric_grid(question) -> list[float]:
    scaling = ((question.api_json or {}).get("question") or {}).get("scaling") or {}
    grid = scaling.get("continuous_range")
    if isinstance(grid, list) and len(grid) == question.cdf_size:
        return [float(value) for value in grid]
    size = max(question.cdf_size, 2)
    return [
        question.lower_bound + (question.upper_bound - question.lower_bound) * index / (size - 1)
        for index in range(size)
    ]


def standardized_cdf(raw_cdf: list[float], question) -> list[float]:
    lower, upper = raw_cdf[0], raw_cdf[-1]
    span = max(upper - lower, 1e-9)
    lower_open = bool(getattr(question, "open_lower_bound", False))
    upper_open = bool(getattr(question, "open_upper_bound", False))
    size = len(raw_cdf)
    result = []
    for index, value in enumerate(raw_cdf):
        location = index / (size - 1)
        rescaled = (value - lower) / span
        if lower_open and upper_open:
            point = 0.988 * rescaled + 0.01 * location + 0.001
        elif lower_open:
            point = 0.989 * rescaled + 0.01 * location + 0.001
        elif upper_open:
            point = 0.989 * rescaled + 0.01 * location
        else:
            point = 0.99 * rescaled + 0.01 * location
        result.append(min(1.0, max(0.0, point)))
    return [max(value, result[index - 1] if index else 0.0) for index, value in enumerate(result)]


def numeric_fallback_cdf(question) -> list[float]:
    grid = numeric_grid(question)
    forecast = monthly_series_forecast(question)
    if forecast is None:
        mean = (question.lower_bound + question.upper_bound) / 2
        sigma = max((question.upper_bound - question.lower_bound) * 0.18, 1e-9)
    else:
        mean, sigma = forecast
        padding = (question.upper_bound - question.lower_bound) * 0.02
        mean = min(question.upper_bound - padding, max(question.lower_bound + padding, mean))
    raw = [normal_cdf(value, mean, sigma) for value in grid]
    return standardized_cdf(raw, question)


def binary_fallback_probability(question: BinaryQuestion) -> float:
    community_prediction = question.community_prediction_at_access_time
    if community_prediction is None:
        return BINARY_PRIOR_YES
    blended = 0.8 * community_prediction + 0.2 * BINARY_PRIOR_YES
    return clamp_probability(blended)


def uniform_cdf(size: int) -> list[float]:
    size = max(int(size or 201), 2)
    if size == 2:
        return [0.0, 1.0]
    return [index / (size - 1) for index in range(size)]


def post_baseline_forecast(client: MetaculusClient, question) -> bool:
    try:
        if isinstance(question, BinaryQuestion):
            prediction = binary_fallback_probability(question)
            client.post_binary_question_prediction(question.id_of_question, prediction)
            detail = f"binary {prediction:.3f}"
        elif isinstance(question, MultipleChoiceQuestion):
            options = list(question.options or [])
            if not options:
                logger.warning("Skipping %s: multiple-choice question has no options", question.id_of_question)
                return False
            probability = 1 / len(options)
            client.post_multiple_choice_question_prediction(
                question.id_of_question, {option: probability for option in options}
            )
            detail = f"multiple choice uniform {probability:.3f}"
        elif isinstance(question, (NumericQuestion, DiscreteQuestion, DateQuestion)):
            cdf_values = numeric_fallback_cdf(question)
            client.post_numeric_question_prediction(question.id_of_question, cdf_values)
            detail = f"fallback cdf length {len(cdf_values)}"
        else:
            logger.warning("Skipping %s: unsupported question type %s", question.id_of_question, type(question).__name__)
            return False
    except Exception as exc:
        logger.warning("Baseline forecast failed for question %s: %s", question.id_of_question, exc)
        return False

    logger.info("Posted baseline forecast for question %s (%s)", question.id_of_question, detail)
    return True


def forecast_question_list(client: MetaculusClient, questions: list, max_questions: int) -> tuple[int, int]:
    unforecasted = [question for question in questions if not question.already_forecasted]
    unforecasted.sort(
        key=lambda question: (
            question.close_time.timestamp() if question.close_time else 4102444800,
            -(question.question_weight or 1),
        )
    )
    selected = unforecasted[:max_questions]
    posted = sum(post_baseline_forecast(client, question) for question in selected)
    return posted, len(selected)


def active_tournaments() -> list[dict]:
    response = requests.get(
        "https://www.metaculus.com/api/projects/tournaments/", timeout=30
    )
    response.raise_for_status()
    now = datetime.now(timezone.utc)
    tournaments = []
    for row in response.json():
        close_raw = row.get("close_date")
        if not close_raw:
            continue
        try:
            close_time = datetime.fromisoformat(close_raw.replace("Z", "+00:00"))
        except ValueError:
            continue
        if close_time <= now:
            continue
        row["_close_time"] = close_time
        tournaments.append(row)
    return tournaments


def enrollment_rotation(tournaments: list[dict]) -> list[dict]:
    def priority(row):
        prize = float(row.get("prize_pool") or 0)
        bot_status = row.get("bot_leaderboard_status") or ""
        bot_prize_priority = 0 if bot_status in {"include", "bots_only"} else 1
        return (
            bot_prize_priority,
            -prize,
            row["_close_time"],
            row.get("name") or "",
        )

    return sorted(tournaments, key=priority)


def tournament_questions(client: MetaculusClient, tournament_id) -> list:
    try:
        return client.get_all_open_questions_from_tournament(tournament_id)
    except Exception as exc:
        logger.warning("Could not retrieve questions for %s: %s", tournament_id, exc)
        return []


def run_baseline_mode(args) -> tuple[int, int]:
    client = MetaculusClient(token=require_env("METACULUS_TOKEN"))
    if args.mode == "futureeval":
        tournament_ids = [
            MetaculusClient.CURRENT_AI_COMPETITION_ID,
            MetaculusClient.CURRENT_MINIBENCH_ID,
        ]
    elif args.mode == "animal":
        tournament_ids = [33016]
    elif args.mode == "market_pulse":
        tournament_ids = [MetaculusClient.CURRENT_MARKET_PULSE_ID]
    elif args.mode == "cup":
        tournament_ids = [MetaculusClient.CURRENT_METACULUS_CUP_ID]
    elif args.mode == "enroll":
        tournament_ids = []
    else:
        raise ValueError(f"Unknown mode {args.mode}")

    if args.mode == "enroll":
        tournaments = [
            row
            for row in enrollment_rotation(active_tournaments())
            if (row.get("slug") or str(row.get("id"))) not in CORE_TOURNAMENT_SLUGS
        ]
        total_posted = 0
        total_selected = 0
        enrolled_tournaments = 0
        for row in tournaments:
            if enrolled_tournaments >= args.tournament_target:
                break
            slug = row.get("slug") or str(row.get("id"))
            posted, selected = forecast_question_list(
                client,
                tournament_questions(client, slug),
                args.questions_per_tournament,
            )
            if selected:
                enrolled_tournaments += 1
            total_posted += posted
            total_selected += selected
        return total_posted, total_selected

    questions = []
    for tournament_id in tournament_ids:
        questions.extend(tournament_questions(client, tournament_id))
    return forecast_question_list(client, questions, args.max_questions)


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )
    parser = argparse.ArgumentParser(description="Post baseline forecasts when model inference is unavailable")
    parser.add_argument(
        "--mode",
        choices=["futureeval", "animal", "market_pulse", "cup", "enroll"],
        required=True,
    )
    parser.add_argument("--max-questions", type=int, default=30)
    parser.add_argument("--tournament-target", type=int, default=int(os.getenv("ENROLLMENT_TOURNAMENT_TARGET", "5")))
    parser.add_argument("--questions-per-tournament", type=int, default=int(os.getenv("ENROLLMENT_QUESTIONS_PER_TOURNAMENT", "1")))
    args = parser.parse_args()

    posted, selected = run_baseline_mode(args)
    logger.info("Baseline fallback posted %s of %s selected unforecasted question(s)", posted, selected)
    if selected and posted == 0:
        raise SystemExit(1)
