"""Pull settled Kalshi weather markets + intraday candlesticks for backtesting.

READ-ONLY market data. Uses Kalshi's PUBLIC market-data API (no auth, no account
access, no orders). Caches one JSON per event-day so re-running resumes where it
left off.

Scope (this run): 5 liquid cities, last 60 days, hourly candles.

Output: C:\\Reports\\PurpleSalmon\\kalshi_history\\{series}\\{event_ticker}.json
  { event, series, markets: [ {ticker, result, strike_type, floor_strike,
    cap_strike, open_time, close_time, candles: [...]} ] }

The per-bucket `result` ('yes'/'no') is authoritative settlement ground truth —
the YES bucket is the temperature range the day actually settled in.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

API = "https://api.elections.kalshi.com/trade-api/v2"
OUT = Path(r"C:\Reports\PurpleSalmon\kalshi_history")

CITIES = {
    "Atlanta": "KXHIGHTATL", "Austin": "KXHIGHAUS", "Boston": "KXHIGHTBOS",
    "Chicago": "KXHIGHCHI", "DC": "KXHIGHTDC", "Dallas": "KXHIGHTDAL",
    "Denver": "KXHIGHDEN", "Houston": "KXHIGHTHOU", "LA": "KXHIGHLAX",
    "Las Vegas": "KXHIGHTLV", "Miami": "KXHIGHMIA", "Minneapolis": "KXHIGHTMIN",
    "NYC": "KXHIGHNY", "New Orleans": "KXHIGHTNOLA", "OKC": "KXHIGHTOKC",
    "Philadelphia": "KXHIGHPHIL", "Phoenix": "KXHIGHTPHX",
    "San Antonio": "KXHIGHTSATX", "San Francisco": "KXHIGHTSFO",
    "Seattle": "KXHIGHTSEA",
}
DAYS = 60
PERIOD_MIN = 60          # hourly candles
THROTTLE_S = 0.12        # polite spacing between calls

_session = requests.Session()
_session.headers["Accept"] = "application/json"


def _get(path: str, params: dict | None = None, tries: int = 4) -> dict | None:
    for attempt in range(tries):
        try:
            r = _session.get(f"{API}{path}", params=params, timeout=25)
        except requests.RequestException as e:
            wait = 2.0 * (attempt + 1)
            print(f"  [net] {type(e).__name__}; retrying in {wait:.0f}s")
            time.sleep(wait)
            continue
        if r.status_code == 429:
            wait = 1.5 * (attempt + 1)
            print(f"  [429] backing off {wait:.1f}s")
            time.sleep(wait)
            continue
        if r.status_code >= 400:
            print(f"  [{r.status_code}] {path} {r.text[:160]}")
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


def list_settled(series: str, min_close_ts: int) -> list[dict]:
    out: list[dict] = []
    cursor = None
    while True:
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


def pull_candles(series: str, ticker: str, start_ts: int, end_ts: int) -> list[dict]:
    d = _get(f"/series/{series}/markets/{ticker}/candlesticks",
             {"start_ts": start_ts, "end_ts": end_ts, "period_interval": PERIOD_MIN})
    return (d or {}).get("candlesticks", []) if d else []


def main() -> None:
    min_close = int(time.time() - DAYS * 86400)
    OUT.mkdir(parents=True, exist_ok=True)
    grand = {"events": 0, "markets": 0, "candles": 0, "skipped": 0}

    for city, series in CITIES.items():
        sdir = OUT / series
        sdir.mkdir(parents=True, exist_ok=True)
        print(f"\n=== {city} ({series}) ===")
        markets = list_settled(series, min_close)
        # group markets by event (one day)
        by_event: dict[str, list[dict]] = {}
        for m in markets:
            ev = m.get("event_ticker") or m.get("ticker", "").rsplit("-", 1)[0]
            by_event.setdefault(ev, []).append(m)
        print(f"  {len(markets)} settled markets across {len(by_event)} days")

        for ev, ms in sorted(by_event.items()):
            cache = sdir / f"{ev}.json"
            if cache.exists():
                grand["skipped"] += 1
                continue
            rec = {"event": ev, "series": series, "city": city, "markets": []}
            for m in ms:
                st = _to_ts(m.get("open_time"))
                et = _to_ts(m.get("close_time"))
                candles = pull_candles(series, m["ticker"], st, et) if st and et else []
                rec["markets"].append({
                    "ticker": m.get("ticker"),
                    "result": m.get("result"),
                    "strike_type": m.get("strike_type"),
                    "floor_strike": m.get("floor_strike"),
                    "cap_strike": m.get("cap_strike"),
                    "open_time": m.get("open_time"),
                    "close_time": m.get("close_time"),
                    "volume": m.get("volume"),
                    "candles": candles,
                })
                grand["candles"] += len(candles)
            cache.write_text(json.dumps(rec), encoding="utf-8")
            grand["events"] += 1
            grand["markets"] += len(ms)
            print(f"  saved {ev}: {len(ms)} buckets, "
                  f"{sum(len(x['candles']) for x in rec['markets'])} candles")

    print(f"\nDONE. new events={grand['events']} markets={grand['markets']} "
          f"candles={grand['candles']} (skipped {grand['skipped']} cached events)")
    print(f"Cache: {OUT}")


if __name__ == "__main__":
    main()
