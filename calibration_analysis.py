"""Market calibration + mispricing trends across the full Kalshi candle cache.

READ-ONLY. Uses ALL between-bucket observations (every city, every day, every
bucket) with real intraday prices + real settlement to answer:

  1. CALIBRATION: when a bucket trades at price P (H hrs pre-close), how often does
     it settle YES? Deviation from the diagonal = favorite-longshot bias = edge.
  2. NET EV by price decile: where (if anywhere) is buying profitable after fees?
  3. PER-CITY favorite EV: which cities are systematically mis-priced.
  4. DIRECTIONAL bias: does the realized high land above/below the implied favorite,
     by city (a persistent over/under-forecast tell).

Benchmarks nothing on Maxwell — pure market structure. Huge N, so trends here are
far more trustworthy than the 14-pick Maxwell findings.
"""

from __future__ import annotations

import glob
import json
import os
from collections import defaultdict

import big_backtest as bb

CACHE = r"C:\Reports\PurpleSalmon\kalshi_history"
OUT = r"C:\Reports\PurpleSalmon\calibration-report.md"
H = 12  # hours before close


def events():
    for f in glob.glob(os.path.join(CACHE, "*", "*.json")):
        try:
            yield json.load(open(f, encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue


def main() -> None:
    obs = []                       # (ask, is_yes) for every between bucket
    fav_by_city = defaultdict(list)  # city -> (fav_ask, fav_is_yes)
    offset_by_city = defaultdict(list)  # city -> (yes_floor - fav_floor) bucket steps
    n_events = 0

    for ev in events():
        ms = [m for m in ev["markets"] if m.get("strike_type") == "between"
              and m.get("floor_strike") is not None]
        if len(ms) < 3:
            continue
        ct = bb.close_ts(ev["markets"])
        if ct is None:
            continue
        target = ct - H * 3600
        ms.sort(key=lambda m: m["floor_strike"])
        asks = []
        for m in ms:
            a, _b = bb.ask_bid_at(m.get("candles") or [], target)
            asks.append(a)
            if a is not None and 0 < a < 100:
                obs.append((a, m.get("result") == "yes"))
        valid = [(i, a) for i, a in enumerate(asks) if a is not None and 0 < a < 100]
        if not valid:
            continue
        n_events += 1
        fav_i = max(valid, key=lambda x: x[1])[0]
        fav = ms[fav_i]
        fav_by_city[ev["city"]].append((asks[fav_i], fav.get("result") == "yes"))
        # directional offset: which bucket actually won vs favorite index
        yes_i = next((i for i, m in enumerate(ms) if m.get("result") == "yes"), None)
        if yes_i is not None:
            offset_by_city[ev["city"]].append(yes_i - fav_i)

    report(obs, fav_by_city, offset_by_city, n_events)


def ev_net(ask, is_yes):
    return (100 if is_yes else 0) - ask - bb.fee_cents(ask)


def report(obs, fav_by_city, offset_by_city, n_events):
    L = ["# Market Calibration & Mispricing Trends", ""]
    L.append(f"Events: {n_events}. Bucket observations: {len(obs)}. "
             f"Price = yes_ask {H}h before close; outcome = real settlement.")
    L.append("")

    L.append("## 1. Calibration by price decile (the big one)")
    L.append("If the market is fair, Realized YES% ≈ avg price, and Net EV ≈ 0 "
             "(minus fees). Realized% > price = underpriced (buy edge); "
             "Realized% < price = overpriced (fade edge).")
    L.append("| Price band ¢ | N | Avg price | Realized YES% | Net EV ¢/ct |")
    L.append("|--------------|---|-----------|---------------|-------------|")
    bands = [(1, 10), (11, 20), (21, 30), (31, 40), (41, 50),
             (51, 60), (61, 70), (71, 80), (81, 90), (91, 99)]
    for lo, hi in bands:
        sub = [(a, y) for a, y in obs if lo <= a <= hi]
        n = len(sub)
        if not n:
            L.append(f"| {lo}-{hi} | 0 | - | - | - |")
            continue
        avg = sum(a for a, _ in sub) / n
        realized = 100 * sum(1 for _, y in sub if y) / n
        ev = sum(ev_net(a, y) for a, y in sub) / n
        L.append(f"| {lo}-{hi} | {n} | {avg:.0f} | {realized:.0f}% | {ev:+.1f} |")
    L.append("")

    L.append(f"## 2. Buy-the-favorite by city (N events per city), entry {H}h pre-close")
    L.append("| City | N | Fav win% | Net EV ¢/ct |")
    L.append("|------|---|----------|-------------|")
    for city in sorted(fav_by_city, key=lambda c: -sum(ev_net(a, y) for a, y in fav_by_city[c]) / max(len(fav_by_city[c]), 1)):
        rows = fav_by_city[city]
        n = len(rows)
        win = 100 * sum(1 for _, y in rows if y) / n
        ev = sum(ev_net(a, y) for a, y in rows) / n
        L.append(f"| {city} | {n} | {win:.0f}% | {ev:+.1f} |")
    L.append("")

    L.append("## 3. Directional bias: did the realized high land above/below the favorite?")
    L.append("Mean bucket-steps (realized YES bucket − favorite bucket). "
             "Positive = highs run hotter than the market's favorite (buy-above edge); "
             "negative = cooler. Each step = 2°F.")
    L.append("| City | N | Mean offset (steps) | % above fav | % below fav |")
    L.append("|------|---|---------------------|-------------|-------------|")
    for city in sorted(offset_by_city):
        offs = offset_by_city[city]
        n = len(offs)
        mean = sum(offs) / n
        above = 100 * sum(1 for o in offs if o > 0) / n
        below = 100 * sum(1 for o in offs if o < 0) / n
        L.append(f"| {city} | {n} | {mean:+.2f} | {above:.0f}% | {below:.0f}% |")
    L.append("")

    open(OUT, "w", encoding="utf-8").write("\n".join(L))
    print("\n".join(L).replace("−", "-").encode("ascii", "replace").decode())
    print(f"\nWrote {OUT}")


if __name__ == "__main__":
    main()
