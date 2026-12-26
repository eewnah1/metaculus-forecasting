import argparse
import json
import math
import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

from integrations.keenable_searcher import KeenableSearcher

API_BASE = "https://www.metaculus.com/api"
TOKENHUB_URL = "https://console.transwarp-cloud.com/tokenhub/v1/chat/completions"
OMNIAKEY_URL = "https://api.omniakey.com/v1/chat/completions"

MANUAL_TOURNAMENTS = [
    {"id": 33136, "name": "Flucasting Tournament 2026/27", "tier": 1},
    {"id": 1886, "name": "Forecasting Our World in Data", "tier": 1},
    {"id": 1756, "name": "Climate Tipping Points", "tier": 2},
    {"id": 33108, "name": "Metaculus Cup Fall 2026", "tier": 2},
    {"id": 32920, "name": "Labor Automation Tournament", "tier": 3},
    {"id": 32722, "name": "POTUS Predictions", "tier": 3},
    {"id": 32829, "name": "U.S. Democracy Threat Index", "tier": 3},
    {"id": 32840, "name": "US Midterms 2026", "tier": 3},
    {"id": 1998, "name": "The Sagan Space Tournament", "tier": 4},
    {"id": 32821, "name": "AI Pathways Tournament", "tier": 4},
]


def parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def auth_headers() -> dict[str, str]:
    token = os.getenv("METACULUS_TOKEN", "").strip()
    return {"Authorization": f"Token {token}", "Accept-Language": "en"} if token else {}


def get_json_with_retries(url: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    response = None
    for attempt in range(5):
        response = requests.get(url, params=params, headers=auth_headers(), timeout=40)
        if response.status_code != 429:
            break
        retry_after = float(response.headers.get("Retry-After") or 5 * (2**attempt))
        time.sleep(min(retry_after, 60))
    response.raise_for_status()
    return response.json()


def tournament_lookup() -> dict[int, dict[str, Any]]:
    data = get_json_with_retries(f"{API_BASE}/projects/tournaments/")
    return {int(row["id"]): row for row in data if row.get("id")}


def tournament_posts(identifier: int) -> list[dict[str, Any]]:
    url = f"{API_BASE}/posts/"
    params: dict[str, Any] | None = {
        "limit": 100,
        "tournaments": identifier,
        "statuses": "open",
        "with_cp": "true",
        "include_conditional_cps": "false",
    }
    posts = []
    for _ in range(8):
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


def compact_json(value: Any, limit: int = 1000) -> str:
    if value in (None, "", [], {}):
        return "not provided"
    text = json.dumps(value, ensure_ascii=False, sort_keys=True)
    return text[:limit] + ("..." if len(text) > limit else "")


def collect_questions() -> list[dict[str, Any]]:
    tournaments = tournament_lookup()
    now = datetime.now(timezone.utc)
    collected = []
    seen = set()
    for config in MANUAL_TOURNAMENTS:
        row = tournaments.get(config["id"], {})
        try:
            posts = tournament_posts(config["id"])
        except Exception as exc:
            print(f"Could not scan {config['name']}: {exc}")
            continue
        for post in posts:
            for question in post_questions(post):
                if question.get("status") != "open" or question.get("id") in seen:
                    continue
                close_time = parse_time(question.get("scheduled_close_time") or post.get("scheduled_close_time"))
                if close_time and close_time <= now:
                    continue
                seen.add(question.get("id"))
                days_to_close = (close_time - now).total_seconds() / 86400 if close_time else 9999
                prize = float(row.get("prize_pool") or 0)
                question_count = max(int(row.get("questions_count") or 1), 1)
                urgency = 4.0 if days_to_close <= 30 else 2.5 if days_to_close <= 120 else 1.4 if days_to_close <= 365 else 0.6
                workload_bonus = 1.5 / math.sqrt(question_count)
                prize_score = math.log10(prize + 10)
                tier_penalty = {1: 0.0, 2: 0.25, 3: 0.8, 4: 1.2}.get(config["tier"], 1.0)
                weight = float(question.get("question_weight") or 1)
                score = urgency * (prize_score + workload_bonus) * weight - tier_penalty
                collected.append(
                    {
                        "tournament": config["name"],
                        "tournament_id": config["id"],
                        "prize": prize,
                        "post": post,
                        "question": question,
                        "close_time": close_time,
                        "days_to_close": days_to_close,
                        "score": score,
                    }
                )
    return sorted(collected, key=lambda row: (-row["score"], row["days_to_close"]))


def calibration_notes() -> str:
    path = Path(__file__).with_name("calibration_summary.md")
    if not path.exists():
        return "No resolved-outcome calibration summary is available yet; use conservative calibration."
    return path.read_text(encoding="utf-8", errors="ignore")[:1800]


def research_question(title: str) -> str:
    try:
        return KeenableSearcher(max_results=4, timeout_seconds=20).get_formatted_results(title)[:2500]
    except Exception as exc:
        return f"Web search unavailable: {exc.__class__.__name__}"


def question_payload(item: dict[str, Any]) -> str:
    question = item["question"]
    post = item["post"]
    details = {
        "tournament": item["tournament"],
        "tournament_prize_usd": item["prize"],
        "post_title": post.get("title"),
        "question_title": question.get("title") or question.get("label") or post.get("title"),
        "question_type": question.get("type"),
        "question_weight": question.get("question_weight"),
        "url": f"https://www.metaculus.com/questions/{post.get('id')}/",
        "scheduled_close_time": question.get("scheduled_close_time") or post.get("scheduled_close_time"),
        "scheduled_resolve_time": question.get("scheduled_resolve_time") or post.get("scheduled_resolve_time"),
        "description": question.get("description") or (post.get("group_of_questions") or {}).get("description"),
        "resolution_criteria": question.get("resolution_criteria") or (post.get("group_of_questions") or {}).get("resolution_criteria"),
        "fine_print": question.get("fine_print") or (post.get("group_of_questions") or {}).get("fine_print"),
        "options": question.get("options"),
        "unit": question.get("unit"),
        "scaling": question.get("scaling"),
        "open_lower_bound": question.get("open_lower_bound"),
        "open_upper_bound": question.get("open_upper_bound"),
        "aggregations": question.get("aggregations"),
    }
    return json.dumps(details, ensure_ascii=False, indent=2)[:9000]


def latest_forecast_values(question: dict[str, Any]) -> list[float] | None:
    latest = ((question.get("my_forecasts") or {}).get("latest") or {})
    values = latest.get("forecast_values")
    if isinstance(values, list) and values:
        return [float(value) for value in values]
    return None


def numeric_grid_for_question(question: dict[str, Any], size: int = 201) -> list[float]:
    scaling = question.get("scaling") or {}
    grid = scaling.get("continuous_range")
    if isinstance(grid, list) and grid:
        return [float(value) for value in grid]
    lower = scaling.get("range_min", question.get("resolution_lower_bound"))
    upper = scaling.get("range_max", question.get("resolution_upper_bound"))
    try:
        lower_value = float(lower)
        upper_value = float(upper)
    except (TypeError, ValueError):
        return []
    return [lower_value + (upper_value - lower_value) * index / (size - 1) for index in range(size)]


def normal_cdf(value: float, mean: float, sigma: float) -> float:
    return 0.5 * (1 + math.erf((value - mean) / (sigma * math.sqrt(2))))


def heuristic_numeric_cdf(question: dict[str, Any]) -> tuple[list[float], list[float]]:
    grid = numeric_grid_for_question(question)
    if not grid:
        return [], []
    span = max(grid[-1] - grid[0], 1e-9)
    mean = (grid[0] + grid[-1]) / 2
    sigma = span * 0.18
    return grid, [normal_cdf(value, mean, sigma) for value in grid]


def percentile_grid_values(question: dict[str, Any], cdf: list[float]) -> dict[int, float]:
    grid = numeric_grid_for_question(question, len(cdf))
    if not grid or not cdf:
        return {}
    if len(grid) != len(cdf):
        grid = [grid[0] + (grid[-1] - grid[0]) * index / (len(cdf) - 1) for index in range(len(cdf))]
    result = {}
    for percentile in [10, 20, 40, 60, 80, 90]:
        target = percentile / 100
        index = min(range(len(cdf)), key=lambda i: abs(cdf[i] - target))
        result[percentile] = grid[index]
    return result


def format_forecast_value(question_type: str, value: float) -> str:
    if question_type == "date":
        try:
            return datetime.fromtimestamp(value, timezone.utc).strftime("%Y-%m-%d")
        except (OverflowError, OSError, ValueError):
            return f"{value:.0f}"
    if abs(value) >= 1000:
        return f"{value:,.0f}"
    return f"{value:.4g}"


def suggested_forecast_text(question: dict[str, Any]) -> tuple[str, bool]:
    question_type = question.get("type") or ""
    values = latest_forecast_values(question)
    used_existing = values is not None
    if question_type == "binary":
        probability = values[0] if values else 0.35
        return f"Probability YES: **{probability * 100:.1f}%**", used_existing
    if question_type == "multiple_choice":
        options = list(question.get("options") or [])
        if values and options and len(values) == len(options):
            parts = [f"{option} {probability * 100:.1f}%" for option, probability in zip(options, values)]
        elif options:
            parts = [f"{option} {100 / len(options):.1f}%" for option in options]
        else:
            parts = ["uniform across available options"]
        return "; ".join(parts), used_existing
    if question_type in {"numeric", "discrete", "date"}:
        cdf = values
        if cdf is None:
            _, cdf = heuristic_numeric_cdf(question)
        percentiles = percentile_grid_values(question, cdf or [])
        if percentiles:
            rendered = "/".join(
                f"p{percentile} {format_forecast_value(question_type, value)}"
                for percentile, value in percentiles.items()
            )
            return rendered, used_existing
    return "No reliable numeric suggestion available; inspect manually.", used_existing


def fallback_draft(item: dict[str, Any], research: str, error: Exception) -> str:
    question = item["question"]
    post = item["post"]
    suggestion, used_existing = suggested_forecast_text(question)
    source = (
        "Uses the existing visible bot forecast as a starting point because model inference is unavailable."
        if used_existing
        else "No model inference or existing bot forecast is available, so this is a conservative heuristic prior."
    )
    research_lines = []
    for line in research.splitlines():
        cleaned = line.strip().strip("- ")
        if cleaned and not cleaned.startswith("#") and "http" not in cleaned.lower():
            research_lines.append(cleaned[:220])
        if len(research_lines) == 3:
            break
    if not research_lines:
        research_lines = ["No usable web-search summary was available in the automated queue."]
    close = question.get("scheduled_close_time") or post.get("scheduled_close_time") or "unknown"
    return f"""1. **Suggested forecast** — {suggestion}

2. **Confidence** — **Low**. {source} Treat this as a starting point only.

3. **Evidence and reasoning**
- Automated model inference failed with `{error.__class__.__name__}`; this fallback preserves queue coverage rather than pretending to be full research.
- Resolution criteria and fine print should be checked carefully before any manual submission.
- Scheduled close: `{close}`.
- Recent search snapshot: {research_lines[0]}
- Additional context: {research_lines[1] if len(research_lines) > 1 else 'not available'}
- Additional context: {research_lines[2] if len(research_lines) > 2 else 'not available'}

4. **Community/market comparison** — Aggregate community data is unavailable or hidden in the API response for this question. Do not assume the suggestion is independent of crowd information.

5. **What would change this forecast** — material news after the queue was generated; clarification of resolution criteria; a visible community/market aggregate substantially different from the draft; new authoritative data before close.

6. **Manual submission notes** — This is a degraded fallback draft because the normal research model is unavailable. Review the linked question directly and submit only if you independently agree."""


def call_transwarp(prompt: str) -> str:
    token = os.getenv("TRANSWARP_TOKENHUB_API_KEY", "").strip()
    if not token:
        raise RuntimeError("TRANSWARP_TOKENHUB_API_KEY is required")
    payload: dict[str, Any] = {
        "model": os.getenv("MANUAL_QUEUE_MODEL", "deepseek-v4.1-flash"),
        "messages": [
            {
                "role": "system",
                "content": "You are a calibrated expert forecaster assisting a human who will independently review and manually submit forecasts. Be concise, evidence-driven, and explicit about uncertainty. Never imply the human must accept the draft.",
            },
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.2,
        "max_tokens": 1600,
        "reasoning_effort": "low",
    }
    for attempt in range(4):
        response = requests.post(
            TOKENHUB_URL,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json=payload,
            timeout=180,
        )
        if response.status_code == 400 and "reasoning_effort" in payload:
            payload.pop("reasoning_effort", None)
            continue
        if response.status_code in {429, 500, 502, 503, 504}:
            time.sleep(5 * (2**attempt))
            continue
        response.raise_for_status()
        data = response.json()
        return data["choices"][0]["message"]["content"].strip()
    response.raise_for_status()
    raise RuntimeError("Transwarp request failed")


def call_omniakey(prompt: str) -> str:
    token = os.getenv("OMNIAKEY_API_KEY", "").strip()
    if not token:
        raise RuntimeError("OMNIAKEY_API_KEY is required")
    models = [os.getenv("OMNIAKEY_MANUAL_QUEUE_MODEL", "gemini-3.8-flash")]
    backup_model = os.getenv("OMNIAKEY_MANUAL_QUEUE_BACKUP_MODEL", "qwen3.8-flash")
    if backup_model not in models:
        models.append(backup_model)
    last_error: Exception | None = None
    for model in models:
        try:
            response = requests.post(
                OMNIAKEY_URL,
                headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                json={
                    "model": model,
                    "messages": [
                        {
                            "role": "system",
                            "content": "You are a calibrated expert forecaster assisting a human who will independently review and manually submit forecasts. Be concise, evidence-driven, and explicit about uncertainty.",
                        },
                        {"role": "user", "content": prompt},
                    ],
                    "temperature": 0.2,
                    "max_tokens": 1600,
                },
                timeout=180,
            )
            response.raise_for_status()
            content = (response.json()["choices"][0]["message"].get("content") or "").strip()
            if content:
                return content
            last_error = RuntimeError(f"{model} returned empty content")
        except Exception as exc:
            last_error = exc
    raise RuntimeError(f"Omniakey request failed: {last_error}")


def transwarp_available() -> bool:
    token = os.getenv("TRANSWARP_TOKENHUB_API_KEY", "").strip()
    if not token:
        return False
    try:
        response = requests.post(
            TOKENHUB_URL,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json={
                "model": os.getenv("MANUAL_QUEUE_MODEL", "deepseek-v4.1-flash"),
                "messages": [{"role": "user", "content": "OK"}],
                "max_tokens": 16,
            },
            timeout=20,
        )
        return response.status_code == 200
    except Exception:
        return False


def build_prompt(item: dict[str, Any], research: str) -> str:
    return f"""Prepare one human-review forecasting draft. The user will personally inspect, edit if needed, and manually submit; this draft must not be treated as an automated submission.

Calibration feedback:
{calibration_notes()}

Question data:
{question_payload(item)}

Recent web search results:
{research}

Return exactly these sections:
1. **Suggested forecast** — for binary give probability YES; for multiple choice give percentages summing to 100%; for numeric/discrete give percentiles 10/20/40/60/80/90 plus a short range interpretation.
2. **Confidence** — low/medium/high and why.
3. **Evidence and reasoning** — 3–6 concise bullets, including base rates and resolution-criteria details.
4. **Community/market comparison** — if aggregate data is present, say whether to be above/below/near it and why; otherwise say unavailable.
5. **What would change this forecast** — 2–4 triggers.
6. **Manual submission notes** — anything ambiguous the user must check before submitting."""


def select_queue_items(items: list[dict[str, Any]], target: int) -> list[dict[str, Any]]:
    state_path = Path(os.getenv("MANUAL_QUEUE_STATE_PATH", "manual_queue_state.json"))
    try:
        state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
    except Exception:
        state = {}
    now = datetime.now(timezone.utc)

    def freshness_key(item: dict[str, Any]) -> tuple[int, float, float]:
        queued_at = (state.get(str(item["post"].get("id"))) or {}).get("queued_at")
        if not queued_at:
            group = 0
            age_days = 9999.0
        else:
            try:
                queued_time = datetime.fromisoformat(queued_at)
                age_days = (now - queued_time).total_seconds() / 86400
            except Exception:
                age_days = 9999.0
            group = 0 if age_days >= 14 else 1
        return (group, -item["score"], -age_days)

    selected = sorted(items, key=freshness_key)[:target]
    for item in selected:
        state[str(item["post"].get("id"))] = {"queued_at": now.isoformat(), "tournament": item["tournament"]}
    state_path.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return selected


def make_queue(items: list[dict[str, Any]], target: int) -> str:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lines = [
        "# Manual Metaculus review queue",
        "",
        "@eewnah1",
        "",
        f"Generated: {now}",
        "",
        "These are drafts only. Review the resolution criteria, exercise your own judgment, and manually submit anything you agree with.",
        "",
        "## Queue order",
    ]
    for index, item in enumerate(items[:target], 1):
        close = item["close_time"].strftime("%Y-%m-%d") if item["close_time"] else "unknown"
        lines.append(
            f"{index}. **{item['tournament']}** — {item['question'].get('title') or item['post'].get('title')} — closes {close} — priority score {item['score']:.2f}"
        )
    lines.append("\n---\n")
    use_transwarp = transwarp_available()
    print(f"Primary manual-queue inference available: {use_transwarp}")

    def make_draft(index_item: tuple[int, dict[str, Any]]) -> tuple[int, dict[str, Any], str, str, str]:
        index, item = index_item
        post = item["post"]
        question = item["question"]
        title = question.get("title") or question.get("label") or post.get("title") or "Untitled"
        print(f"Drafting {index}/{target}: {title}")
        research = research_question(title)
        prompt = build_prompt(item, research)
        if use_transwarp:
            try:
                draft = call_transwarp(prompt)
            except Exception:
                draft = ""
        else:
            draft = ""
        if not draft:
            try:
                draft = call_omniakey(prompt)
            except Exception as fallback_exc:
                draft = fallback_draft(item, research, fallback_exc)
        close = question.get("scheduled_close_time") or post.get("scheduled_close_time") or "unknown"
        return index, item, title, close, draft

    workers = max(1, int(os.getenv("MANUAL_QUEUE_PARALLELISM", "2")))
    with ThreadPoolExecutor(max_workers=workers) as executor:
        drafted = list(executor.map(make_draft, enumerate(items[:target], 1)))
    for index, item, title, close, draft in drafted:
        question = item["question"]
        post = item["post"]
        lines.extend(
            [
                f"## {index}. {title}",
                "",
                f"- Tournament: **{item['tournament']}**",
                f"- Type: `{question.get('type')}`",
                f"- Close: `{close}`",
                f"- Link: https://www.metaculus.com/questions/{post.get('id')}/",
                "",
                draft,
                "",
                "---",
                "",
            ]
        )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", default="manual_review_queue.md")
    parser.add_argument("--target", type=int, default=int(os.getenv("MANUAL_QUESTION_TARGET", "10")))
    args = parser.parse_args()
    items = collect_questions()
    print(f"Collected {len(items)} open manual-review questions")
    selected = select_queue_items(items, args.target)
    print(f"Selected {len(selected)} manual-review question(s)")
    report = make_queue(selected, args.target)
    with open(args.output, "w", encoding="utf-8") as file:
        file.write(report)
    print(f"Wrote {args.output}")


if __name__ == "__main__":
    main()
