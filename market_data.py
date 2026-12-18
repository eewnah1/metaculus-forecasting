import csv
import io
import math
import statistics
from datetime import datetime, timezone

import requests

USER_AGENT = {"User-Agent": "Mozilla/5.0 Metaculus research bot"}


def pct_stats(values):
    values = sorted(v for v in values if v is not None and math.isfinite(v))
    if not values:
        return "insufficient data"

    def quantile(q):
        pos = (len(values) - 1) * q
        lo = int(math.floor(pos))
        hi = int(math.ceil(pos))
        if lo == hi:
            return values[lo]
        return values[lo] * (hi - pos) + values[hi] * (pos - lo)

    return (
        f"n={len(values)}, mean={statistics.fmean(values):.2f}, "
        f"stdev={statistics.pstdev(values):.2f}, "
        f"p10={quantile(0.10):.2f}, p50={quantile(0.50):.2f}, "
        f"p90={quantile(0.90):.2f}, min={values[0]:.2f}, max={values[-1]:.2f}"
    )


def fmt_rows(rows, count=8):
    lines = []
    for row in rows[-count:]:
        extras = ""
        if row.get("high") is not None:
            extras = f", high={row['high']:.2f}"
        lines.append(f"{row['date']}: close={row['close']:.2f}{extras}")
    return "\n".join(lines)


def yahoo_series(symbol, range_="1y"):
    response = requests.get(
        f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}",
        params={"range": range_, "interval": "1d", "includeAdjustedClose": "true"},
        headers=USER_AGENT,
        timeout=25,
    )
    response.raise_for_status()
    result = response.json()["chart"]["result"][0]
    timestamps = result.get("timestamp") or []
    quote = result["indicators"]["quote"][0]
    closes = quote.get("close") or []
    highs = quote.get("high") or []
    adjusted = (result["indicators"].get("adjclose") or [{}])[0].get("adjclose") or closes
    rows = []
    for i, ts in enumerate(timestamps):
        close = adjusted[i] if i < len(adjusted) else None
        raw_close = closes[i] if i < len(closes) else None
        high = highs[i] if i < len(highs) else None
        if close is None:
            continue
        rows.append(
            {
                "date": datetime.fromtimestamp(ts, timezone.utc).date().isoformat(),
                "close": float(close),
                "raw_close": float(raw_close) if raw_close is not None else None,
                "high": float(high) if high is not None else None,
            }
        )
    return rows


def fred_series(series_id):
    response = requests.get(
        f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}",
        headers=USER_AGENT,
        timeout=35,
    )
    response.raise_for_status()
    rows = []
    for item in csv.DictReader(io.StringIO(response.text)):
        raw = item.get(series_id) or item.get("VALUE") or ""
        if raw in ("", "."):
            continue
        rows.append({"date": item["observation_date"], "close": float(raw), "high": None})
    return rows[-520:]


def windowed_returns(rows, window=10):
    return [
        (rows[i]["close"] / rows[i - window]["close"] - 1) * 100
        for i in range(window, len(rows))
        if rows[i - window]["close"]
    ]


def windowed_highs(rows, window=10):
    values = []
    for i in range(max(0, len(rows) - 260), len(rows)):
        chunk = rows[max(0, i - window + 1) : i + 1]
        highs = [row["high"] for row in chunk if row.get("high") is not None]
        if highs:
            values.append(max(highs))
    return values


def aligned_rows(left, right):
    right_by_date = {row["date"]: row for row in right}
    pairs = []
    for row in left:
        other = right_by_date.get(row["date"])
        if other:
            pairs.append((row["date"], row["close"], other["close"]))
    return pairs


def relative_return_appendix(title, left_symbol, right_symbol, left_name, right_name):
    left = yahoo_series(left_symbol)
    right = yahoo_series(right_symbol)
    pairs = aligned_rows(left, right)
    window = 10
    diffs = []
    for i in range(window, len(pairs)):
        left_ret = (pairs[i][1] / pairs[i - window][1] - 1) * 100
        right_ret = (pairs[i][2] / pairs[i - window][2] - 1) * 100
        diffs.append(left_ret - right_ret)

    def recent_diff(days):
        if len(pairs) <= days:
            return None
        left_ret = (pairs[-1][1] / pairs[-1 - days][1] - 1) * 100
        right_ret = (pairs[-1][2] / pairs[-1 - days][2] - 1) * 100
        return left_ret - right_ret

    return f"""
Quantitative market data appendix for this exact question
Question: {title}
Data retrieved: {datetime.now(timezone.utc).date().isoformat()} UTC. Prices are Yahoo Finance daily adjusted closes for stocks or continuous futures closes for futures.
Latest paired date: {pairs[-1][0] if pairs else 'unavailable'}
{left_name} ({left_symbol}) latest: {left[-1]['close']:.2f}; recent rows:
{fmt_rows(left, 6)}
{right_name} ({right_symbol}) latest: {right[-1]['close']:.2f}; recent rows:
{fmt_rows(right, 6)}
Historical rolling 10-trading-day return difference, {left_name} minus {right_name}, in percentage points: {pct_stats(diffs)}
Recent return differences in percentage points: 5 trading days={fmt_optional(recent_diff(5))}, 10 trading days={fmt_optional(recent_diff(10))}, 20 trading days={fmt_optional(recent_diff(20))}.
The target period is about two trading weeks, so the rolling 10-trading-day distribution is the most directly relevant historical reference, but regime changes and current news should adjust it.
"""


def fmt_optional(value):
    return "unavailable" if value is None else f"{value:.2f}"


def level_appendix(title, rows, source_name, unit, high_target=False):
    changes_10 = [
        rows[i]["close"] - rows[i - 10]["close"] for i in range(10, len(rows))
    ]
    ret_10 = windowed_returns(rows, 10)
    latest = rows[-1]
    parts = [
        f"""
Quantitative market data appendix for this exact question
Question: {title}
Data retrieved: {datetime.now(timezone.utc).date().isoformat()} UTC from {source_name}.
Latest observation: {latest['date']}: {latest['close']:.2f} {unit}
Recent observations:
{fmt_rows(rows, 10)}
Historical rolling 10-trading-day absolute changes in {unit}: {pct_stats(changes_10)}
Historical rolling 10-trading-day percentage changes: {pct_stats(ret_10)}
"""
    ]
    if high_target:
        parts.append(
            f"Historical rolling 10-trading-day maxima of daily highs in {unit}: {pct_stats(windowed_highs(rows, 10))}\n"
        )
        recent_highs = [row["high"] for row in rows[-10:] if row.get("high") is not None]
        if recent_highs:
            parts.append(f"Maximum daily high over the most recent 10 trading days: {max(recent_highs):.2f} {unit}\n")
    parts.append(
        "The target period is about two trading weeks. Use the latest level, recent trend, rolling two-week volatility, and mean-reversion or regime evidence rather than simply extrapolating one recent move."
    )
    return "".join(parts)


def build_market_appendix(title):
    try:
        if "maximum intraday value of the VIX" in title:
            return level_appendix(
                title,
                yahoo_series("^VIX"),
                "Yahoo Finance ^VIX daily OHLC",
                "VIX points",
                high_target=True,
            )
        if "UST 10Y Yield" in title:
            return level_appendix(
                title,
                fred_series("DGS10"),
                "FRED DGS10 daily treasury constant maturity yield",
                "percentage points",
            )
        if "High Yield Option-Adjusted Spread" in title:
            return level_appendix(
                title,
                fred_series("BAMLH0A0HYM2"),
                "FRED BAMLH0A0HYM2 ICE BofA US High Yield Option-Adjusted Spread",
                "percentage points",
            )
        if "Nvidia's stock price returns exceed Microsoft's" in title:
            return relative_return_appendix(title, "NVDA", "MSFT", "Nvidia", "Microsoft")
        if "Nvidia's stock price returns exceed Apple's" in title:
            return relative_return_appendix(title, "NVDA", "AAPL", "Nvidia", "Apple")
        if "Nasdaq-100 Futures" in title and "S&P 500 Futures" in title:
            return relative_return_appendix(title, "NQ=F", "ES=F", "Nasdaq-100 futures", "S&P 500 futures")
        if "Gold Futures" in title and "S&P 500 Futures" in title:
            return relative_return_appendix(title, "GC=F", "ES=F", "Gold futures", "S&P 500 futures")
        if "Crude Oil Futures" in title and "S&P 500 Futures" in title:
            return relative_return_appendix(title, "CL=F", "ES=F", "Crude oil futures", "S&P 500 futures")
    except Exception as exc:
        return f"Quantitative market data appendix unavailable due to data retrieval error: {exc}\n"
    return ""


if __name__ == "__main__":
    print(build_market_appendix("What will be the maximum intraday value of the VIX over these biweekly periods in Q4 2026? (Dec 21 - Jan 1)"))
