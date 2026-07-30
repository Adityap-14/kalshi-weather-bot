"""
structural_history_puller.py

Pulls settled markets + hourly candlesticks for the calibration-scan leader
series (non-weather), into the same cache layout kalshi_history_puller.py uses
for weather, so structural_tail_sell.py can backtest the favorite-longshot
short at full N.

Reuses the weather puller's API helpers. READ-ONLY public market data.
Output: C:\\Reports\\PurpleSalmon\\kalshi_history\\{series}\\{event}.json
"""

from __future__ import annotations

import json
import time

from kalshi_history_puller import OUT, _get, _to_ts, list_settled, pull_candles

# Calibration-scan leaders (6/10): fat cheap-band premium or inverted
# favorite mispricing. Spotify dailies included as the entertainment probe.
SERIES = [
    "KXTNOTED",      # 10Y Treasury daily close   (+5.9 pts cheap band)
    "KXUSDJPY",      # USD/JPY daily              (+5.4)
    "KXEURUSD",      # EUR/USD daily              (+4.0)
    "KXTRUFTSA",     # Truflation TSA daily       (+5.5)
    "KXAAAGASD",     # AAA gas daily              (inverted: favorites cheap)
    "KXSPOTIFYD",    # Spotify streams daily      (+2.0)
    "KXSPOTIFYGLOBALD",
]
DAYS = 45
MAX_MARKETS_PER_SERIES = 350   # most recent first; keeps the run bounded
MIN_LIFETIME_H = 12


def main() -> None:
    min_close = int(time.time() - DAYS * 86400)
    OUT.mkdir(parents=True, exist_ok=True)

    for series in SERIES:
        sdir = OUT / series
        sdir.mkdir(parents=True, exist_ok=True)
        markets = [m for m in list_settled(series, min_close)
                   if m.get("result") in ("yes", "no")]
        markets = [
            m for m in markets
            if (_to_ts(m.get("close_time")) or 0) - (_to_ts(m.get("open_time")) or 0)
            >= MIN_LIFETIME_H * 3600
        ]
        markets.sort(key=lambda m: m.get("close_time") or "", reverse=True)
        markets = markets[:MAX_MARKETS_PER_SERIES]

        by_event: dict[str, list[dict]] = {}
        for m in markets:
            ev = m.get("event_ticker") or m.get("ticker", "").rsplit("-", 1)[0]
            by_event.setdefault(ev, []).append(m)
        print(f"=== {series}: {len(markets)} markets / {len(by_event)} events ===")

        for ev, ms in sorted(by_event.items()):
            cache = sdir / f"{ev}.json"
            if cache.exists():
                continue
            rec = {"event": ev, "series": series, "markets": []}
            for m in ms:
                st, et = _to_ts(m.get("open_time")), _to_ts(m.get("close_time"))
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
            cache.write_text(json.dumps(rec), encoding="utf-8")
            print(f"  saved {ev}: {len(ms)} markets")

    print(f"DONE. Cache: {OUT}")


if __name__ == "__main__":
    main()
