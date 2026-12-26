import argparse
import asyncio
import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

import requests

from bot_helpers import print_run_summary_banner, print_startup_banner, silence_noisy_dependencies

silence_noisy_dependencies()

from forecasting_tools import GeneralLlm, MetaculusClient


class TranswarpLlm(GeneralLlm):
    _api_call_semaphores = {}

    @classmethod
    def _api_call_semaphore(cls):
        loop = asyncio.get_running_loop()
        if loop not in cls._api_call_semaphores:
            cls._api_call_semaphores[loop] = asyncio.Semaphore(2)
        return cls._api_call_semaphores[loop]

    async def _mockable_direct_call_to_model(self, prompt):
        async with self._api_call_semaphore():
            return await super()._mockable_direct_call_to_model(prompt)

from main import FallTemplateBot2026
from market_data import build_market_appendix


def calibration_notes(max_chars: int = 1800) -> str:
    path = Path(__file__).with_name("calibration_summary.md")
    if not path.exists():
        return ""
    text = path.read_text(encoding="utf-8", errors="ignore").strip()
    if not text:
        return ""
    return "Calibration feedback from resolved forecasts:\n" + text[:max_chars]


class EnhancedFallTemplateBot(FallTemplateBot2026):
    _structure_output_validation_samples = 1

    async def run_research(self, question):
        research = await super().run_research(question)
        sections = []
        calibration = calibration_notes()
        if calibration:
            sections.append(calibration)
        market_appendix = await asyncio.to_thread(
            build_market_appendix, question.question_text
        )
        if market_appendix:
            sections.append(market_appendix)
        if sections:
            return "\n\n".join(sections) + "\n\nWeb search research:\n" + research
        return research

    async def summarize_research(self, question, research):
        marker = "\n\nWeb search research:\n"
        if marker in research:
            context_appendix, web_research = research.split(marker, 1)
            web_summary = await super().summarize_research(question, web_research)
            return context_appendix + "\n\nSummarized web research:\n" + web_summary
        return await super().summarize_research(question, research)


logger = logging.getLogger(__name__)

TRANSWARP_BASE_URL = "https://console.transwarp-cloud.com/tokenhub/v1"
OMNIAKEY_BASE_URL = "https://api.omniakey.com/v1"

BOT_TOURNAMENTS = [
    MetaculusClient.CURRENT_AI_COMPETITION_ID,
    MetaculusClient.CURRENT_MINIBENCH_ID,
]
MARKET_PULSE_TOURNAMENTS = [MetaculusClient.CURRENT_MARKET_PULSE_ID]
CUP_TOURNAMENTS = [MetaculusClient.CURRENT_METACULUS_CUP_ID]
LONGFORM_TOURNAMENTS = ["ACX2026", "climate"]
ANIMAL_FUTURES_TOURNAMENTS = [33016]
CORE_TOURNAMENT_SLUGS = {
    "market-pulse-26q4",
    "fall-futureeval-2026",
    "metaculus-cup-fall-2026",
    "ACX2026",
    "climate",
    "minibench",
    "33016",
}

TOURNAMENT_URLS = {
    "futureeval": "https://www.metaculus.com/tournament/fall-futureeval-2026/",
    "market_pulse": "https://www.metaculus.com/tournament/market-pulse-26q4/",
    "market_pulse_close": "https://www.metaculus.com/tournament/market-pulse-26q4/",
    "cup": "https://www.metaculus.com/tournament/metaculus-cup-fall-2026/",
    "longform": "https://www.metaculus.com/tournaments/",
    "animal": "https://www.metaculus.com/tournament/animal-futures/",
    "enroll": "https://www.metaculus.com/tournaments/",
    "all": "https://www.metaculus.com/tournaments/",
    "test": "https://www.metaculus.com/tournament/bot-testing-area/",
}


def require_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} is required")
    return value


def select_inference_provider() -> None:
    if os.getenv("LLM_PROVIDER") or not os.getenv("OMNIAKEY_API_KEY"):
        return
    transwarp_key = os.getenv("TRANSWARP_TOKENHUB_API_KEY", "").strip()
    if not transwarp_key:
        os.environ["LLM_PROVIDER"] = "omniakey"
        return
    try:
        response = requests.post(
            f"{TRANSWARP_BASE_URL}/chat/completions",
            headers={"Authorization": f"Bearer {transwarp_key}", "Content-Type": "application/json"},
            json={
                "model": "glm-5.3-flash",
                "messages": [{"role": "user", "content": "OK"}],
                "max_tokens": 16,
            },
            timeout=20,
        )
        if response.status_code != 200:
            logger.warning("Primary inference preflight failed with HTTP %s; using alternate provider", response.status_code)
            os.environ["LLM_PROVIDER"] = "omniakey"
    except Exception as exc:
        logger.warning("Primary inference preflight failed (%s); using alternate provider", exc.__class__.__name__)
        os.environ["LLM_PROVIDER"] = "omniakey"


def transwarp_llm(
    model: str, *, temperature: float, timeout: int, max_tokens: int
) -> GeneralLlm:
    use_omniakey = os.getenv("LLM_PROVIDER", "transwarp").strip().lower() == "omniakey"
    if use_omniakey and model in {"deepseek-v4.1-flash", "glm-5.3", "glm-5.3-flash"}:
        model = os.getenv("OMNIAKEY_FORECAST_MODEL", "gemini-3.8-flash")
    return TranswarpLlm(
        model=f"openai/{model}",
        api_key=require_env("OMNIAKEY_API_KEY" if use_omniakey else "TRANSWARP_TOKENHUB_API_KEY"),
        base_url=OMNIAKEY_BASE_URL if use_omniakey else TRANSWARP_BASE_URL,
        temperature=temperature,
        timeout=timeout,
        allowed_tries=2,
        max_tokens=max_tokens,
        reasoning_effort="low",
    )


def make_llms() -> dict[str, GeneralLlm | str]:
    select_inference_provider()
    return {
        "default": transwarp_llm(
            "deepseek-v4.1-flash", temperature=0.25, timeout=180, max_tokens=6000
        ),
        "summarizer": transwarp_llm(
            "deepseek-v4.1-flash", temperature=0, timeout=120, max_tokens=2500
        ),
        "parser": transwarp_llm(
            "deepseek-v4.1-flash", temperature=0, timeout=120, max_tokens=2000
        ),
        "researcher": "keenable",
    }


def make_bot(token: str, *, skip_previous: bool) -> FallTemplateBot2026:
    return EnhancedFallTemplateBot(
        research_reports_per_question=1,
        predictions_per_research_report=int(os.getenv("PREDICTIONS_PER_RESEARCH_REPORT", "3")),
        use_research_summary_to_forecast=True,
        publish_reports_to_metaculus=True,
        folder_to_save_reports_to=None,
        skip_previously_forecasted_questions=skip_previous,
        extra_metadata_in_explanation=True,
        llms=make_llms(),
        metaculus_client=MetaculusClient(token=token),
    )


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


def forecast_market_pulse_close_window() -> list:
    bot = make_bot(require_env("METACULUS_TOKEN"), skip_previous=False)
    close_hours = float(os.getenv("MARKET_CLOSE_WINDOW_HOURS", "72"))
    update_gap_hours = float(os.getenv("MARKET_UPDATE_GAP_HOURS", "3"))
    now_ts = datetime.now(timezone.utc).timestamp()
    cutoff_ts = now_ts + close_hours * 3600
    minimum_gap_seconds = update_gap_hours * 3600

    questions = []
    for tournament_id in MARKET_PULSE_TOURNAMENTS:
        questions.extend(bot.metaculus_client.get_all_open_questions_from_tournament(tournament_id))

    selected = []
    for question in questions:
        close_time = question.close_time
        if close_time is None or close_time.timestamp() > cutoff_ts:
            continue
        try:
            last_forecast = question.timestamp_of_my_last_forecast
        except Exception:
            last_forecast = None
        last_forecast_ts = last_forecast.timestamp() if last_forecast else 0
        if now_ts - last_forecast_ts >= minimum_gap_seconds:
            selected.append(question)

    logger.info(
        "Found %s Market Pulse question(s) closing within %s hours and due for update",
        len(selected),
        close_hours,
    )
    if not selected:
        return []
    return asyncio.run(bot.forecast_questions(selected, return_exceptions=True))


def forecast_animal_refresh() -> list:
    bot = make_bot(require_env("METACULUS_TOKEN"), skip_previous=False)
    stale_days = float(os.getenv("ANIMAL_REFRESH_DAYS", "7"))
    max_questions = int(os.getenv("ANIMAL_REFRESH_MAX_QUESTIONS", "18"))
    now_ts = datetime.now(timezone.utc).timestamp()
    questions = []
    for tournament_id in ANIMAL_FUTURES_TOURNAMENTS:
        questions.extend(bot.metaculus_client.get_all_open_questions_from_tournament(tournament_id))
    selected = []
    for question in questions:
        try:
            last_forecast = question.timestamp_of_my_last_forecast
        except Exception:
            last_forecast = None
        last_forecast_ts = last_forecast.timestamp() if last_forecast else 0
        if now_ts - last_forecast_ts >= stale_days * 86400:
            selected.append(question)
    selected.sort(key=lambda question: question.close_time.timestamp() if question.close_time else 4102444800)
    selected = selected[:max_questions]
    logger.info("Refreshing %s stale Animal Futures forecast(s)", len(selected))
    if not selected:
        return []
    return asyncio.run(bot.forecast_questions(selected, return_exceptions=True))


def forecast_enrollment() -> list:
    bot = make_bot(require_env("METACULUS_TOKEN"), skip_previous=True)
    tournament_target = int(os.getenv("ENROLLMENT_TOURNAMENT_TARGET", "5"))
    questions_per_tournament = int(os.getenv("ENROLLMENT_QUESTIONS_PER_TOURNAMENT", "1"))
    tournaments = [
        row
        for row in enrollment_rotation(active_tournaments())
        if (row.get("slug") or str(row.get("id"))) not in CORE_TOURNAMENT_SLUGS
    ]
    logger.info("Considering %s non-core active tournaments for enrollment", len(tournaments))

    reports = []
    enrolled_tournaments = 0
    for row in tournaments:
        if enrolled_tournaments >= tournament_target:
            break
        slug = row.get("slug") or str(row.get("id"))
        try:
            questions = bot.metaculus_client.get_all_open_questions_from_tournament(slug)
        except Exception as exc:
            logger.warning("Could not retrieve questions for %s: %s", slug, exc)
            continue
        unforecasted = [question for question in questions if not question.already_forecasted]
        unforecasted.sort(
            key=lambda question: (
                question.close_time.timestamp() if question.close_time else 4102444800,
                -(question.question_weight or 1),
            )
        )
        if not unforecasted:
            logger.info("No unforecasted open questions in %s", slug)
            continue
        selected = unforecasted[:questions_per_tournament]
        logger.info(
            "Enrolling in %s (%s) with %s question(s)",
            row.get("name"),
            slug,
            len(selected),
        )
        reports.extend(
            asyncio.run(bot.forecast_questions(selected, return_exceptions=True))
        )
        enrolled_tournaments += 1
    return reports


def forecast_in_mode(run_mode: str):
    if run_mode == "futureeval":
        bot = make_bot(require_env("METACULUS_TOKEN"), skip_previous=True)
        tournament_ids = BOT_TOURNAMENTS
    elif run_mode == "market_pulse":
        bot = make_bot(require_env("METACULUS_TOKEN"), skip_previous=False)
        tournament_ids = MARKET_PULSE_TOURNAMENTS
    elif run_mode == "market_pulse_close":
        return forecast_market_pulse_close_window()
    elif run_mode == "cup":
        bot = make_bot(require_env("METACULUS_TOKEN"), skip_previous=False)
        tournament_ids = CUP_TOURNAMENTS
    elif run_mode == "longform":
        bot = make_bot(require_env("METACULUS_TOKEN"), skip_previous=False)
        tournament_ids = LONGFORM_TOURNAMENTS
    elif run_mode == "animal":
        bot = make_bot(require_env("METACULUS_TOKEN"), skip_previous=True)
        tournament_ids = ANIMAL_FUTURES_TOURNAMENTS
    elif run_mode == "animal_refresh":
        return forecast_animal_refresh()
    elif run_mode == "enroll":
        return forecast_enrollment()
    elif run_mode == "all":
        return (
            forecast_in_mode("futureeval")
            + forecast_in_mode("market_pulse")
            + forecast_in_mode("cup")
            + forecast_in_mode("longform")
            + forecast_in_mode("animal")
            + forecast_in_mode("enroll")
        )
    elif run_mode == "test":
        bot = make_bot(require_env("METACULUS_TOKEN"), skip_previous=False)
        tournament_ids = ["bot-testing-area"]
    else:
        raise ValueError(f"Unknown mode {run_mode}")

    reports = []
    for tournament_id in tournament_ids:
        reports.extend(
            asyncio.run(bot.forecast_on_tournament(tournament_id, return_exceptions=True))
        )
    return reports


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )
    parser = argparse.ArgumentParser(description="Forecast all active Metaculus tournaments")
    parser.add_argument(
        "--mode",
        choices=["futureeval", "market_pulse", "market_pulse_close", "cup", "longform", "animal", "animal_refresh", "enroll", "all", "test"],
        default="all",
    )
    args = parser.parse_args()
    run_mode: Literal[
        "futureeval", "market_pulse", "market_pulse_close", "cup", "longform", "animal", "animal_refresh", "enroll", "all", "test"
    ] = args.mode

    print_startup_banner(run_mode, will_publish=True)
    try:
        forecast_reports = forecast_in_mode(run_mode)
    except Exception as exc:
        print(f"❌  Setup failed: {exc}")
        sys.exit(1)

    from forecasting_tools import ForecastReport

    valid_count = sum(isinstance(report, ForecastReport) for report in forecast_reports)
    if valid_count == 0 and forecast_reports:
        exit_code = 1
    else:
        exit_code = 0
    print_run_summary_banner(
        forecast_reports,
        will_publish=True,
        tournament_url=TOURNAMENT_URLS.get(run_mode),
    )
    sys.exit(exit_code)
