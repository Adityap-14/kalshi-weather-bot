"""
calibration_scan.py

Kalshi-WIDE calibration scan: which domains have the fattest favorite-longshot
premium (and thinnest pricing efficiency)?

Motivation: the crowd-wisdom literature (arXiv 2602.19520) finds miscalibration
varies by DOMAIN; Whelan et al. find longshots overpriced category-wide. Our
weather corner is heavily priced by visible regulars — the play is to find the
sleepier series where the same structural tilt is bigger, then point the
forward-test harness there.

Method (PUBLIC market-data API, no auth, no orders):
  1. Enumerate /series per category, keep recurring ones (frequency daily or
     weekly) — one-off events can't build N, and the sports-parlay firehose
     (50k+/week) never surfaces them when paging all markets blind.
  2. Pull settled markets per series over the last LOOKBACK_DAYS; keep series
     with >= MIN_SETTLED_PER_SERIES binary settles of >= MIN_LIFETIME_H life.
  3. For up to MARKETS_PER_SERIES recent markets per series, pull hourly
     candlesticks and read the traded price ~HORIZON_H hours before close.
  4. Per series and price band: implied (avg price) vs realized YES rate.
     Longshot premium = implied − realized on the cheap band (sell-side edge).

Writes: C:\\Reports\\PurpleSalmon\\calibration-scan-report.md
        C:\\Reports\\PurpleSalmon\\calibration-scan-rows.jsonl   (raw, reusable)
Read-only. $0. Polite throttling; runtime a few minutes.
"""

from __future__ import annotations

import json
import statistics
import time
from datetime import datetime
from pathlib import Path

import requests

API = "https://api.elections.kalshi.com/trade-api/v2"
REPORTS = Path(r"C:\Reports\PurpleSalmon")
REPORT_MD = REPORTS / "calibration-scan-report.md"
ROWS_OUT = REPORTS / "calibration-scan-rows.jsonl"

LOOKBACK_DAYS = 45
MAX_SERIES = 22
# Short-lived markets (parlays, hourly crypto) have no price HORIZON_H before
# close; recurring daily/weekly series are the calibration targets.
MIN_LIFETIME_H = 12
FREQUENCIES = ("daily", "weekly")
CATEGORIES = [
    "Climate and Weather", "Economics", "Financials", "Politics",
    "Entertainment", "Companies", "Science and Technology",
    "Transportation", "Health", "World", "Crypto",
]
MARKETS_PER_SERIES = 30
MIN_SETTLED_PER_SERIES = 60    # need N to say anything
HORIZON_H = 8                  # price read this many hours before close
THROTTLE_S = 0.12
PRICE_BANDS = [(2, 20), (21, 50), (51, 80), (81, 98)]

_session = requests.Session()
_session.headers["Accept"] = "application/json"


def _get(path: str, params: dict | None = None, tries: int = 4) -> dict | None:
    for attempt in range(tries):
        try:
            r = _session.get(f"{API}{path}", params=params, timeout=25)
        except requests.RequestException:
            time.sleep(1.5 * (attempt + 1))
            continue
        if r.status_code == 429:
            time.sleep(1.5 * (attempt + 1))
            continue
        if r.status_code >= 400:
            return None
        time.sleep(THROTTLE_S)
        return r.json()
    return None


def _to_ts(s: str | None) -> int | None:
    if not s:
        return None
    try:
        return int(datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp())
    except ValueError:
        return None


def series_of(m: dict) -> str:
    ev = m.get("event_ticker") or m.get("ticker", "")
    return ev.split("-")[0]


def recurring_series() -> list[dict]:
    """All daily/weekly series across categories, with category attached."""
    out, seen = [], set()
    for cat in CATEGORIES:
        d = _get("/series", {"category": cat})
        series = (d or {}).get("series", [])
        kept = [s for s in series if s.get("frequency") in FREQUENCIES]
        print(f"  {cat}: {len(series)} series, {len(kept)} recurring")
        for s in kept:
            if s["ticker"] not in seen:
                seen.add(s["ticker"])
                out.append({"ticker": s["ticker"], "category": cat,
                            "title": s.get("title")})
    return out


def settled_for_series(series: str, min_close_ts: int) -> list[dict]:
    out, cursor = [], None
    for _ in range(5):
        params = {"series_ticker": series, "status": "settled",
                  "min_close_ts": min_close_ts, "limit": 1000}
        if cursor:
            params["cursor"] = cursor
        d = _get("/markets", params)
        if not d:
            break
        out.extend(d.get("markets", []))
        cursor = d.get("cursor")
        if not cursor:
            break
    return out


def price_at_horizon(series: str, m: dict) -> int | None:
    """Traded price (cents) ~HORIZON_H hours before close, from hourly candles."""
    close_ts = _to_ts(m.get("close_time"))
    if not close_ts:
        return None
    target = close_ts - HORIZON_H * 3600
    d = _get(f"/series/{series}/markets/{m['ticker']}/candlesticks",
             {"start_ts": target - 12 * 3600, "end_ts": target + 3600,
              "period_interval": 60})
    candles = (d or {}).get("candlesticks", [])

    def _cents(sub: dict | None) -> int | None:
        v = (sub or {}).get("close_dollars")
        try:
            return round(float(v) * 100) if v is not None else None
        except (TypeError, ValueError):
            return None

    best = mid = None
    for c in candles:
        ts = c.get("end_period_ts")
        if ts is None or ts > target + 3600:
            continue
        px = _cents(c.get("price"))
        if px is not None:
            best = px
        bid, ask = _cents(c.get("yes_bid")), _cents(c.get("yes_ask"))
        # Quiet hours have no trades; a tight quote is still a usable price.
        if bid is not None and ask is not None and 0 < ask - bid <= 10:
            mid = round((bid + ask) / 2)
    return best if best is not None else mid


def main() -> int:
    min_close = int(time.time()) - LOOKBACK_DAYS * 86400
    print(f"[1/3] enumerating recurring series per category...")
    candidates = recurring_series()
    print(f"  {len(candidates)} recurring series total")

    def lifetime_h(m: dict) -> float:
        ot, ct = _to_ts(m.get("open_time")), _to_ts(m.get("close_time"))
        return (ct - ot) / 3600 if ot and ct else 0.0

    by_series: dict[str, list[dict]] = {}
    cat_of: dict[str, str] = {}
    for c in candidates:
        ms = [m for m in settled_for_series(c["ticker"], min_close)
              if m.get("result") in ("yes", "no")
              and lifetime_h(m) >= MIN_LIFETIME_H]
        if len(ms) >= MIN_SETTLED_PER_SERIES:
            by_series[c["ticker"]] = ms
            cat_of[c["ticker"]] = c["category"]
            print(f"  {c['ticker']} [{c['category']}]: {len(ms)} settled")
    ranked = sorted(by_series.items(), key=lambda kv: -len(kv[1]))
    chosen = ranked[:MAX_SERIES]
    print(f"[2/3] scanning top {len(chosen)}: "
          + ", ".join(f"{s}({len(ms)})" for s, ms in chosen[:12]) + " ...")

    rows = []
    for s, ms in chosen:
        # NOTE: /markets returns volume=None for many series — don't filter on it.
        sample = sorted(ms, key=lambda m: m.get("close_time") or "",
                        reverse=True)[:MARKETS_PER_SERIES]
        got = 0
        for m in sample:
            px = price_at_horizon(s, m)
            if px is None or not (2 <= px <= 98):
                continue
            rows.append({"series": s, "ticker": m["ticker"],
                         "price_c": px, "yes": m["result"] == "yes",
                         "volume": m.get("volume"), "close_time": m.get("close_time")})
            got += 1
        print(f"  {s}: {got} priced markets")

    with ROWS_OUT.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")

    print(f"[3/3] writing report ({len(rows)} priced rows)...")
    lines = [
        "# Kalshi-Wide Calibration Scan — domain-level favorite-longshot premium",
        "",
        f"Generated {datetime.now().isoformat(timespec='seconds')}  ·  "
        f"lookback {LOOKBACK_DAYS}d  ·  price read {HORIZON_H}h before close  ·  "
        f"{len(rows)} markets across {len(chosen)} series",
        "",
        "**Overpriced pts = implied − realized.** Positive on a cheap band means "
        "longshots in that series are overpriced → sell-side (NO/maker) candidate. "
        "Negative on the rich band means favorites are underpriced → buy-side "
        "maker candidate. Weather series are the efficiency benchmark.",
        "",
        "## Cheap band (2-20¢) by series — the longshot premium leaderboard",
        "",
        "| Series | Category | n | Implied | Realized YES | Overpriced pts |",
        "|--------|----------|---|---------|--------------|----------------|",
    ]
    leader = []
    for s, _ in chosen:
        band = [r for r in rows if r["series"] == s and 2 <= r["price_c"] <= 20]
        if len(band) < 8:
            continue
        implied = statistics.mean(r["price_c"] for r in band)
        realized = 100 * sum(1 for r in band if r["yes"]) / len(band)
        leader.append((implied - realized, s, len(band), implied, realized))
    for over, s, n, implied, realized in sorted(leader, reverse=True):
        lines.append(f"| {s} | {cat_of.get(s, '?')} | {n} | {implied:.1f}% | "
                     f"{realized:.1f}% | {over:+.1f} |")

    lines += ["", "## Full calibration by series", ""]
    for s, _ in chosen:
        srows = [r for r in rows if r["series"] == s]
        if not srows:
            continue
        lines += [f"### {s}  [{cat_of.get(s, '?')}]  (n={len(srows)})", "",
                  "| Band | n | Implied | Realized | Overpriced pts |",
                  "|------|---|---------|----------|----------------|"]
        for lo, hi in PRICE_BANDS:
            band = [r for r in srows if lo <= r["price_c"] <= hi]
            if not band:
                lines.append(f"| {lo}-{hi}¢ | 0 | - | - | - |")
                continue
            implied = statistics.mean(r["price_c"] for r in band)
            realized = 100 * sum(1 for r in band if r["yes"]) / len(band)
            lines.append(f"| {lo}-{hi}¢ | {len(band)} | {implied:.1f}% | "
                         f"{realized:.1f}% | {implied - realized:+.1f} |")
        lines.append("")

    REPORT_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"[ok] report -> {REPORT_MD}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
