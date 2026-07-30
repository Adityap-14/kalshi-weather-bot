"""Box-cost calibration: can you optimize by buying only CHEAP boxes? READ-ONLY.

Tests the "prices are different, so optimize selection" idea at scale. For every
city-day, define the market's implied 4-degree box = the favorite bucket + its
higher-ask neighbor. Compute box COST (sum of the two asks ~12h pre-close) and
whether the box HIT (either bucket settled YES). Bin by cost band.

  - If CHEAP boxes (cost 50-65c) HIT more than they cost -> underpriced -> selecting
    cheap boxes is a real edge (optimization works).
  - If realized hit% ~ cost% in every band, in TRAIN and TEST -> calibrated ->
    you can't optimize your way around the price.
"""

from __future__ import annotations

import glob
import json
import statistics as st
from collections import defaultdict

import big_backtest as bb

CACHE = r"C:\Reports\PurpleSalmon\kalshi_history"
H = 12


def main():
    recs = []
    for f in glob.glob(CACHE + r"\*\*.json"):
        try:
            ev = json.load(open(f, encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        ms = [m for m in ev["markets"] if m.get("strike_type") == "between"
              and m.get("floor_strike") is not None]
        if len(ms) < 3:
            continue
        ct = bb.close_ts(ev["markets"])
        if ct is None:
            continue
        ms.sort(key=lambda m: m["floor_strike"])
        target = ct - H * 3600
        asks = []
        for m in ms:
            a, _ = bb.ask_bid_at(m.get("candles") or [], target)
            asks.append(a)
        valid = [(i, a) for i, a in enumerate(asks) if a is not None and 0 < a < 100]
        if len(valid) < 2:
            continue
        fi = max(valid, key=lambda x: x[1])[0]
        # higher-ask neighbor
        nbrs = [j for j in (fi - 1, fi + 1) if 0 <= j < len(ms) and asks[j] is not None
                and 0 < asks[j] < 100]
        if not nbrs:
            continue
        nj = max(nbrs, key=lambda j: asks[j])
        box_cost = asks[fi] + asks[nj]
        if not (0 < box_cost < 130):
            continue
        box_hit = (ms[fi].get("result") == "yes") or (ms[nj].get("result") == "yes")
        fee = bb.fee_cents(asks[fi]) + bb.fee_cents(asks[nj])
        recs.append({"cost": box_cost, "hit": box_hit,
                     "net": (100 if box_hit else 0) - box_cost - fee,
                     "ct": ct})
    report(recs)


def bands(rows):
    out = []
    for lo, hi in [(0, 60), (60, 70), (70, 80), (80, 90), (90, 130)]:
        sub = [r for r in rows if lo <= r["cost"] < hi]
        n = len(sub)
        if not n:
            out.append((lo, hi, 0, 0, 0, 0)); continue
        cost = st.mean(r["cost"] for r in sub)
        hit = 100 * sum(1 for r in sub if r["hit"]) / n
        net = st.mean(r["net"] for r in sub)
        out.append((lo, hi, n, cost, hit, net))
    return out


def report(recs):
    L = ["# Box-Cost Calibration (can you optimize by buying cheap boxes?)", ""]
    L.append(f"City-days: {len(recs)}. Box = favorite bucket + higher-ask neighbor, "
             f"priced {H}h pre-close. HIT = either bucket settled YES.")
    L.append("")
    dated = sorted(recs, key=lambda r: r["ct"]); mid = len(dated) // 2
    for name, rows in [("ALL", recs), ("TRAIN (early)", dated[:mid]), ("TEST (late)", dated[mid:])]:
        L.append(f"## {name} (N={len(rows)})")
        L.append("| Box cost band | N | Avg cost ¢ | Realized hit% | hit−cost | Net EV ¢ |")
        L.append("|---------------|---|-----------|---------------|----------|----------|")
        for lo, hi, n, cost, hit, net in bands(rows):
            if not n:
                L.append(f"| {lo}-{hi} | 0 | - | - | - | - |"); continue
            L.append(f"| {lo}-{hi} | {n} | {cost:.0f} | {hit:.0f}% | {hit-cost:+.0f} | {net:+.1f} |")
        L.append("")
    L.append("## Read")
    L.append("'hit−cost' is the edge in points: positive = box underpriced (buy it). "
             "For the optimization to be real, a cost band must show hit−cost clearly "
             ">0 and net EV >0 in BOTH train and test. If hit ~ cost everywhere, the "
             "market prices boxes at their odds and selection can't beat it.")
    out = r"C:\Reports\PurpleSalmon\box-calibration-report.md"
    open(out, "w", encoding="utf-8").write("\n".join(L))
    print("\n".join(L).replace("¢", "c").replace("−", "-").replace("~", "~").encode("ascii", "replace").decode())
    print(f"\nWrote {out}")


if __name__ == "__main__":
    main()
