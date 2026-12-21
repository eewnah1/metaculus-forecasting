import argparse
import os
import time
from datetime import datetime, timezone
from typing import Any

import requests

API_BASE = "https://www.metaculus.com/api"
BOT_USERNAME = "eewnah1-bot"
HUMAN_USERNAME = "eewnah1"
PRIZE_PROJECTS = [
    (33121, "Fall 2026 FutureEval Bot Tournament"),
    (33131, "Market Pulse Challenge 26Q4"),
    (33016, "Animal Futures Tournament"),
]


def parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def active_tournaments() -> list[dict[str, Any]]:
    response = requests.get(f"{API_BASE}/projects/tournaments/", timeout=30)
    response.raise_for_status()
    now = datetime.now(timezone.utc)
    rows = []
    for row in response.json():
        close_time = parse_time(row.get("close_date"))
        if close_time and close_time > now:
            row["_close_time"] = close_time
            rows.append(row)
    return rows


def auth_headers() -> dict[str, str]:
    token = os.getenv("METACULUS_TOKEN", "").strip()
    return {"Authorization": f"Token {token}"} if token else {}


def tournament_posts(identifier: str | int) -> list[dict[str, Any]]:
    url = f"{API_BASE}/posts/"
    params: dict[str, Any] | None = {
        "limit": 100,
        "tournaments": identifier,
        "statuses": "open",
        "with_cp": "false",
        "include_conditional_cps": "false",
    }
    posts = []
    for _ in range(20):
        response = None
        for attempt in range(5):
            response = requests.get(
                url,
                params=params,
                headers=auth_headers(),
                timeout=40,
            )
            if response.status_code != 429:
                break
            retry_after = float(response.headers.get("Retry-After") or 5 * (2**attempt))
            time.sleep(min(retry_after, 60))
        response.raise_for_status()
        data = response.json()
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


def scan_tournament(row: dict[str, Any], cutoff: float) -> dict[str, Any]:
    identifier = row.get("slug") or row.get("id")
    result = {
        "open": 0,
        "forecasted": 0,
        "forecast_events": 0,
        "forecasts_24h": 0,
        "latest_forecast": 0.0,
        "error": "",
    }
    try:
        posts = tournament_posts(identifier)
        for post in posts:
            for question in post_questions(post):
                if question.get("status") != "open":
                    continue
                result["open"] += 1
                forecasts = ((question.get("my_forecasts") or {}).get("history") or [])
                if forecasts:
                    result["forecasted"] += 1
                result["forecast_events"] += len(forecasts)
                for forecast in forecasts:
                    start_time = float(forecast.get("start_time") or 0)
                    result["latest_forecast"] = max(result["latest_forecast"], start_time)
                    if start_time >= cutoff:
                        result["forecasts_24h"] += 1
    except Exception as exc:
        result["error"] = f"{exc.__class__.__name__}: {exc}"
    return result


def leaderboard_snapshot(project_id: int, username: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    try:
        response = requests.get(f"{API_BASE}/leaderboards/project/{project_id}/", timeout=30)
        response.raise_for_status()
        boards = response.json()
        entries = (boards[0].get("entries") or []) if boards else []
        leader = entries[0] if entries else None
        for entry in entries:
            user = entry.get("user") or {}
            if user.get("username") == username:
                return entry, leader
    except Exception:
        pass
    return None, None


def fmt_score(value: Any) -> str:
    try:
        return f"{float(value):.1f}"
    except (TypeError, ValueError):
        return "—"


def fmt_time(epoch: float) -> str:
    if not epoch:
        return "—"
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def build_report(rows: list[dict[str, Any]], scans: dict[str, dict[str, Any]]) -> str:
    now = datetime.now(timezone.utc)
    date = now.strftime("%Y-%m-%d")
    entered = sum(1 for row in rows if scans[scan_key(row)]["forecasted"] > 0)
    open_count = sum(scans[scan_key(row)]["open"] for row in rows)
    forecasted_count = sum(scans[scan_key(row)]["forecasted"] for row in rows)
    forecasts_24h = sum(scans[scan_key(row)]["forecasts_24h"] for row in rows)
    errors = sum(1 for row in rows if scans[scan_key(row)]["error"])
    eligible = [row for row in rows if row.get("bot_leaderboard_status") in {"include", "bots_only"}]

    lines = [
        f"# Metaculus daily report — {date}",
        "",
        "@eewnah1",
        "",
        "## Summary",
        f"- Active tournaments: **{len(rows)}**",
        f"- Tournaments entered by the bot: **{entered}/{len(rows)}**",
        f"- Open questions scanned: **{open_count}**",
        f"- Open questions with at least one bot forecast: **{forecasted_count}**",
        f"- Bot forecast events in the last 24 hours: **{forecasts_24h}**",
        f"- Bot prize-eligible active tournaments: **{len(eligible)}**",
        f"- Scan errors: **{errors}**",
        "- Daily enrollment target: **5 additional tournaments, 1 question each**",
        "",
        "## Prize-eligible bot competition performance",
        "| Competition | Bot rank | Bot score | Gap to leader | Coverage | Human rank | Prize |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for project_id, name in PRIZE_PROJECTS:
        bot, bot_leader = leaderboard_snapshot(project_id, BOT_USERNAME)
        human, _ = leaderboard_snapshot(project_id, HUMAN_USERNAME)
        row = next((r for r in rows if r.get("id") == project_id), {})
        lines.append(
            "| {} | {} | {} | {} | {} | {} | ${} |".format(
                name,
                bot.get("rank") if bot else "not listed",
                fmt_score(bot.get("score")) if bot else "—",
                fmt_score((bot_leader.get("score") or 0) - (bot.get("score") or 0)) if bot and bot_leader else "—",
                bot.get("coverage") if bot else "—",
                human.get("rank") if human else "not listed",
                row.get("prize_pool") or "0",
            )
        )

    lines.extend([
        "",
        "## Priority interpretation",
        "- Only tournaments whose bot status is `include` or `bots_only` can count automated forecasts for ranks/prizes.",
        "- `exclude_and_show` tournaments may display bot forecasts, but those forecasts do not count for ranks/prizes.",
        "- The next highest-value enrollment target is Animal Futures, then continued Market Pulse close-date updates and FutureEval coverage as questions open.",
        "",
        "## Tournament enrollment scan",
        "| Tournament | Bot status | Prize | Close date | Open questions | Forecasted | Last 24h | Last bot forecast |",
        "|---|---|---:|---|---:|---:|---:|---|",
    ])
    def sort_key(row):
        status_priority = 0 if row.get("bot_leaderboard_status") in {"include", "bots_only"} else 1
        return (status_priority, -float(row.get("prize_pool") or 0), row["_close_time"], row.get("name") or "")

    for row in sorted(rows, key=sort_key):
        scan = scans[scan_key(row)]
        error_note = " ⚠" if scan["error"] else ""
        lines.append(
            "| {} | {} | {} | {} | {} | {} | {} | {} |".format(
                (row.get("name") or "Unnamed").replace("|", "\\|"),
                row.get("bot_leaderboard_status") or "—",
                row.get("prize_pool") or "0",
                row["_close_time"].strftime("%Y-%m-%d"),
                scan["open"],
                str(scan["forecasted"]) + error_note,
                scan["forecasts_24h"],
                fmt_time(scan["latest_forecast"]),
            )
        )
    lines.extend([
        "",
        "## Tomorrow's operating target",
        "- Run progressive enrollment for up to 5 additional tournaments.",
        "- Refresh Market Pulse forecasts because it uses spot scoring near question closes.",
        "- Add/refresh FutureEval forecasts when questions open.",
        "- Build Animal Futures coverage first because it is bot prize-eligible and has the smallest leaderboard field.",
        "",
        "Generated automatically by the repository workflow.",
    ])
    return "\n".join(lines) + "\n"


def scan_key(row: dict[str, Any]) -> str:
    return str(row.get("id"))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", default="metaculus_daily_report.md")
    parser.add_argument("--scan-limit", type=int, default=None)
    args = parser.parse_args()

    rows = active_tournaments()
    if args.scan_limit:
        rows = rows[: args.scan_limit]
    cutoff = time.time() - 24 * 60 * 60
    scans = {}
    for index, row in enumerate(rows, 1):
        print(f"Scanning {index}/{len(rows)}: {row.get('name')}")
        scans[scan_key(row)] = scan_tournament(row, cutoff)
        time.sleep(0.3)
    report = build_report(rows, scans)
    with open(args.output, "w", encoding="utf-8") as file:
        file.write(report)
    print(f"Wrote {args.output}")


if __name__ == "__main__":
    main()
