import argparse
import os
import time
from datetime import datetime, timezone
from typing import Any

import requests

API_BASE = "https://www.metaculus.com/api"


def headers() -> dict[str, str]:
    token = os.getenv("METACULUS_TOKEN", "").strip()
    if not token:
        raise RuntimeError("METACULUS_TOKEN is required")
    return {"Authorization": f"Token {token}", "Accept-Language": "en"}


def get_json_with_retries(url: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    response = None
    for attempt in range(5):
        response = requests.get(url, params=params, headers=headers(), timeout=40)
        if response.status_code != 429:
            break
        retry_after = float(response.headers.get("Retry-After") or 5 * (2**attempt))
        time.sleep(min(retry_after, 60))
    response.raise_for_status()
    return response.json()


def current_user_id() -> int:
    return int(get_json_with_retries(f"{API_BASE}/users/me")["id"])


def resolved_posts(user_id: int, max_pages: int = 8) -> list[dict[str, Any]]:
    url = f"{API_BASE}/posts/"
    params: dict[str, Any] | None = {
        "limit": 100,
        "forecaster_id": user_id,
        "statuses": "resolved",
        "with_cp": "false",
        "include_conditional_cps": "false",
    }
    posts = []
    for _ in range(max_pages):
        data = get_json_with_retries(url, params)
        posts.extend(data.get("results") or [])
        url = data.get("next")
        params = None
        if not url:
            break
        time.sleep(0.4)
    return posts


def post_questions(post: dict[str, Any]) -> list[dict[str, Any]]:
    questions = []
    if post.get("question"):
        questions.append(post["question"])
    group = post.get("group_of_questions") or {}
    questions.extend(group.get("questions") or [])
    return questions


def binary_outcome(resolution: Any) -> float | None:
    if isinstance(resolution, bool):
        return 1.0 if resolution else 0.0
    text = str(resolution or "").strip().lower()
    if text in {"yes", "y", "true", "1", "resolved yes"}:
        return 1.0
    if text in {"no", "n", "false", "0", "resolved no"}:
        return 0.0
    return None


def binary_probability(forecast: dict[str, Any]) -> float | None:
    for key in ("probability_yes", "probability"):
        if key in forecast:
            try:
                return float(forecast[key])
            except (TypeError, ValueError):
                pass
    values = forecast.get("forecast_values")
    if isinstance(values, (int, float)):
        return float(values)
    if not isinstance(values, list) or not values:
        return None
    try:
        if len(values) == 1:
            return float(values[0])
        if len(values) == 2:
            return float(values[1])
    except (TypeError, ValueError):
        return None
    return None


def binary_records(posts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    records = []
    for post in posts:
        for question in post_questions(post):
            if question.get("type") != "binary":
                continue
            outcome = binary_outcome(question.get("resolution"))
            if outcome is None:
                continue
            history = ((question.get("my_forecasts") or {}).get("history") or [])
            if not history:
                continue
            forecast = sorted(history, key=lambda row: row.get("start_time") or 0)[-1]
            probability = binary_probability(forecast)
            if probability is None:
                continue
            probability = min(max(probability, 0.0), 1.0)
            records.append(
                {
                    "question_id": question.get("id"),
                    "title": question.get("title") or post.get("title") or "Untitled",
                    "probability": probability,
                    "outcome": outcome,
                    "brier": (probability - outcome) ** 2,
                }
            )
    return records


def build_summary(records: list[dict[str, Any]]) -> str:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lines = [
        "# Calibration summary",
        "",
        f"Generated: {now}",
        "",
    ]
    if len(records) < 5:
        lines.extend(
            [
                "Resolved binary forecast sample is too small for reliable calibration.",
                "",
                f"Resolved binary forecasts found: {len(records)}. Until at least 5–20 resolved binary forecasts are available, use these operating rules:",
                "- Avoid extreme probabilities unless the evidence is structural or nearly decisive.",
                "- Compare every judgment with base rates, resolution criteria, and the community prediction.",
                "- Re-examine forecasts close to question close, when information value is highest.",
                "- Prefer updating when material evidence changes rather than making cosmetic updates.",
            ]
        )
    else:
        mean_brier = sum(row["brier"] for row in records) / len(records)
        mean_probability = sum(row["probability"] for row in records) / len(records)
        positive_rate = sum(row["outcome"] for row in records) / len(records)
        lines.extend(
            [
                f"Resolved binary forecasts: {len(records)}",
                f"Mean Brier score: {mean_brier:.4f} (lower is better; 0.2500 is uninformative coin-flip calibration)",
                f"Mean forecast probability: {mean_probability:.2%}",
                f"Observed positive rate: {positive_rate:.2%}",
                "",
                "Calibration bins:",
                "| Forecast bin | Count | Mean forecast | Observed positive rate | Mean Brier |",
                "|---|---:|---:|---:|---:|",
            ]
        )
        for low, high in ((0, 0.2), (0.2, 0.4), (0.4, 0.6), (0.6, 0.8), (0.8, 1.000001)):
            subset = [row for row in records if low <= row["probability"] < high]
            if not subset:
                continue
            label = f"{low:.0%}–{min(high, 1.0):.0%}"
            mean_p = sum(row["probability"] for row in subset) / len(subset)
            mean_y = sum(row["outcome"] for row in subset) / len(subset)
            mean_b = sum(row["brier"] for row in subset) / len(subset)
            lines.append(f"| {label} | {len(subset)} | {mean_p:.1%} | {mean_y:.1%} | {mean_b:.3f} |")
        lines.extend(
            [
                "",
                "Operational adjustment:",
                "- If observed positive rates are below forecast probabilities in high bins, be less extreme upward.",
                "- If observed positive rates are above forecast probabilities in low bins, be less extreme downward.",
                "- Preserve uncertainty when resolution criteria are ambiguous or evidence is thin.",
            ]
        )
    lines.extend(["", "Recent resolved binary forecasts:"])
    for row in records[-10:]:
        lines.append(
            f"- {row['title']}: forecast {row['probability']:.1%}, outcome {'YES' if row['outcome'] else 'NO'}, Brier {row['brier']:.3f}"
        )
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", default="calibration_summary.md")
    args = parser.parse_args()
    user_id = current_user_id()
    records = binary_records(resolved_posts(user_id))
    summary = build_summary(records)
    with open(args.output, "w", encoding="utf-8") as file:
        file.write(summary)
    print(f"Wrote {args.output} using {len(records)} resolved binary forecasts")


if __name__ == "__main__":
    main()
