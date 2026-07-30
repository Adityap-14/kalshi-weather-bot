"""Calibration across ALL weather buckets: does each price bin win at its implied rate,
or is the distribution skewed (favorite-longshot)? This is the multi-bucket test —
where, if anywhere, the market misprices the shape. READ-ONLY.

For every weather between-bucket at ~close-8h: take its mid price and whether it won.
Bin by price; compare bin's avg price (implied P) to its actual win rate. edge =
win% - price. + = underpriced (buy), - = overpriced (sell). Then weigh vs ~3c fee+spread.
Also reports the overround (sum of bucket prices per event = the vig you pay).
"""
from __future__ import annotations
import glob, json, math, statistics as st
from collections import defaultdict
import pavlov_agent_settle as pas
import paths

CACHE = str(paths.REPORTS / "kalshi_history")
SERIES = tuple(pas.CITY_SERIES.values())
T_H = 8
BINS = [(0,10),(10,20),(20,30),(30,40),(40,50),(50,60),(60,70),(70,80),(80,90),(90,100)]


def cents(d, *path):
    cur = d
    for k in path:
        cur = (cur or {}).get(k) if isinstance(cur, dict) else None
    try:
        return round(float(cur) * 100) if cur is not None else None
    except (TypeError, ValueError):
        return None


def main():
    g = defaultdict(list)          # bin -> list of (mid, won)
    overrounds = []
    for f in glob.glob(CACHE + r"\*\*.json"):
        try:
            ev = json.load(open(f, encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        ms = [m for m in (ev.get("markets") or [])
              if m.get("strike_type") == "between" and m.get("ticker", "").startswith(SERIES)
              and m.get("result") in ("yes", "no") and m.get("candles")]
        if not ms:
            continue
        close = max((c.get("end_period_ts", 0) for m in ms for c in m["candles"]), default=0)
        ev_sum = 0
        for m in ms:
            entry = None
            for c in sorted(m["candles"], key=lambda x: x.get("end_period_ts", 0)):
                if c.get("end_period_ts", 0) <= close - T_H * 3600:
                    entry = c
            if entry is None:
                continue
            b, a = cents(entry, "yes_bid", "close_dollars"), cents(entry, "yes_ask", "close_dollars")
            if b is None or a is None:
                continue
            mid = (a + b) / 2
            won = m["result"] == "yes"
            ev_sum += mid
            for lo, hi in BINS:
                if lo <= mid < hi:
                    g[(lo, hi)].append((mid, won)); break
        if ev_sum:
            overrounds.append(ev_sum)

    print(f"events: {len(overrounds)}  ·  avg overround (sum of bucket mids): "
          f"{st.mean(overrounds):.0f}c  (100 = fair, >100 = vig you pay)\n")
    print(f"{'price bin':<11}{'N':>5}{'avg price':>10}{'actual win%':>12}{'edge(win-price)':>16}")
    for lo, hi in BINS:
        rows = g[(lo, hi)]
        if len(rows) < 15:
            continue
        n = len(rows)
        ap = st.mean(r[0] for r in rows)
        wr = 100 * sum(r[1] for r in rows) / n
        print(f"{f'{lo}-{hi}':<11}{n:>5}{ap:>9.0f}c{wr:>11.0f}%{wr-ap:>+15.1f}")
    print("\nedge = actual win% - price. + = buy is underpriced, - = sell is overpriced.")
    print("Tradeable only if |edge| > ~3-7c (fee+spread), AND there's size to fill.")


if __name__ == "__main__":
    main()
