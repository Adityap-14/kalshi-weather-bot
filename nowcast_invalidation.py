"""Nowcast tail-invalidation backtest. READ-ONLY.

The refined thesis: do NOT fade tails just for looking expensive. Fade a tail ONLY
once the live station has already INVALIDATED it (past the daily peak, cooling, and
the bucket's floor is above the realized high) AND the market is still bidding YES
up (STALE). The edge = the lag between physical invalidation and repricing.

Combines Kalshi candle prices+settlement with Iowa-Mesonet station temps. For each
upper bucket we find the first moment it is physically dead, and if YES is still
elevated we "buy NO" at the real cost (100 - yes_bid), then settle.

KEY DIAGNOSTIC: how often is YES still elevated at the moment of invalidation, and
what does fading it net after spread+fees. If bots reprice instantly, there will be
almost no stale opportunities (edge gone). If retail sentiment is sticky, there will.
"""

from __future__ import annotations

import bisect
import glob
import json
import os
from collections import defaultdict

import big_backtest as bb

CANDLES = r"C:\Reports\PurpleSalmon\kalshi_history"
METAR = r"C:\Reports\PurpleSalmon\metar"
OUT = r"C:\Reports\PurpleSalmon\nowcast-invalidation-report.md"

DAY_SECONDS = 24 * 3600
DECLINE_MARGIN = 2.0   # current temp must be >= this far below peak to call it "cooling"
FLOOR_MARGIN = 0.5     # bucket floor must exceed realized peak by this to be "dead"
# Only evaluate invalidation in the POST-PEAK EVENING of the event day: between this
# many hours before close. Earlier than this = overnight before the heating day,
# where "declining temp" is just night, not a dead tail.
HRS_TO_CLOSE_MIN = 1.5
HRS_TO_CLOSE_MAX = 9.0


def load_metar() -> dict:
    out = {}
    for f in glob.glob(os.path.join(METAR, "*.json")):
        d = json.load(open(f, encoding="utf-8"))
        obs = d.get("obs") or []
        out[d["city"]] = ([o[0] for o in obs], [o[1] for o in obs])
    return out


def peak_cur(arrs, day_start: int, t: int):
    ts, tmp = arrs
    lo = bisect.bisect_left(ts, day_start)
    hi = bisect.bisect_right(ts, t)
    win = tmp[lo:hi]
    if not win:
        return None, None
    return max(win), win[-1]


def main() -> None:
    metar = load_metar()
    # buckets: list of opportunity dicts
    opps = []
    n_dead_total = 0
    for f in glob.glob(os.path.join(CANDLES, "*", "*.json")):
        try:
            ev = json.load(open(f, encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        city = ev.get("city")
        if city not in metar:
            continue
        ct = bb.close_ts(ev["markets"])
        if ct is None:
            continue
        day_start = ct - DAY_SECONDS
        for m in ev["markets"]:
            if m.get("strike_type") != "between" or m.get("floor_strike") is None:
                continue
            floor = m["floor_strike"]
            result_yes = m.get("result") == "yes"
            candles = sorted((m.get("candles") or []),
                             key=lambda c: c.get("end_period_ts") or 0)
            for c in candles:
                t = c.get("end_period_ts")
                if t is None or not (day_start <= t <= ct):
                    continue
                hrs_to_close = (ct - t) / 3600.0
                if not (HRS_TO_CLOSE_MIN <= hrs_to_close <= HRS_TO_CLOSE_MAX):
                    continue  # only the post-peak evening of the event day
                ask = bb._cents(c, "yes_ask")
                bid = bb._cents(c, "yes_bid")
                if ask is None or bid is None:
                    continue
                peak, cur = peak_cur(metar[city], day_start, t)
                if peak is None or cur is None:
                    continue
                declining = cur <= peak - DECLINE_MARGIN
                dead = (floor > peak + FLOOR_MARGIN) and declining
                if not dead:
                    continue
                # first dead moment for this bucket
                n_dead_total += 1
                no_cost = 100 - bid
                opps.append({
                    "city": city, "floor": floor, "yes_ask_at_inval": ask,
                    "no_cost": no_cost, "result_yes": result_yes,
                    "hrs_to_close": hrs_to_close,
                })
                break  # only the first invalidation moment per bucket

    report(opps, n_dead_total)


def no_net(no_cost, result_yes):
    if not (0 < no_cost < 100):
        return None
    no_win = not result_yes
    return (100 if no_win else 0) - no_cost - bb.fee_cents(no_cost)


def agg(rows):
    rows = [r for r in rows if no_net(r["no_cost"], r["result_yes"]) is not None]
    n = len(rows)
    if not n:
        return (0, 0.0, 0.0, 0.0, 0.0)
    nets = [no_net(r["no_cost"], r["result_yes"]) for r in rows]
    no_wins = sum(1 for r in rows if not r["result_yes"])
    avg_ask = sum(r["yes_ask_at_inval"] for r in rows) / n
    return (n, 100 * no_wins / n, sum(nets) / n, sum(nets) / 100, avg_ask)


def report(opps, n_dead_total):
    L = ["# Nowcast Tail-Invalidation (fade stale dead tails)", ""]
    L.append(f"Dead-bucket moments found: {n_dead_total}. Each = an upper bucket whose "
             "floor is above the realized station peak while the station is cooling. "
             "We 'buy NO' at the first such moment if YES is still bid up. NO cost = "
             "100 − yes_bid; settle vs real result.")
    L.append("")
    L.append("## By how STALE the YES price still is at invalidation")
    L.append("If bots reprice instantly, YES≈1¢ at invalidation (no rows in higher bands). "
             "Elevated YES = sticky sentiment = the edge.")
    L.append("| YES ask @ invalidation | N | NO win% | NO Net EV ¢/ct | Net $ | avg hrs to close |")
    L.append("|------------------------|---|---------|----------------|-------|------------------|")
    bands = [(1, 2), (3, 5), (6, 10), (11, 20), (21, 40), (41, 99)]
    for lo, hi in bands:
        sub = [o for o in opps if lo <= o["yes_ask_at_inval"] <= hi]
        n, w, ev, tot, _ = agg(sub)
        hrs = (sum(o["hrs_to_close"] for o in sub) / len(sub)) if sub else 0
        L.append(f"| {lo}-{hi}¢ | {n} | {w:.0f}% | {ev:+.1f} | {tot:+.2f} | {hrs:.1f} |")
    L.append("")
    # the tradeable subset: YES still >=5c at invalidation
    trad = [o for o in opps if o["yes_ask_at_inval"] >= 5]
    n, w, ev, tot, aa = agg(trad)
    L.append(f"## Tradeable subset (YES ≥ 5¢ at invalidation): "
             f"N={n}, NO win {w:.0f}%, Net EV {ev:+.1f}¢/ct, total {tot:+.2f}, "
             f"avg YES {aa:.0f}¢")
    L.append("")
    L.append("## Read")
    L.append("- If the higher YES-ask bands are EMPTY/tiny → the market reprices dead "
             "tails almost instantly; no retail lag to exploit.")
    L.append("- If they have N and POSITIVE Net EV → there is a real sticky-sentiment "
             "lag: dead tails stay bid up long enough to fade profitably.")
    open(OUT, "w", encoding="utf-8").write("\n".join(L))
    print("\n".join(L).replace("≈", "~").replace("−", "-").replace("¢", "c")
          .encode("ascii", "replace").decode())
    print(f"\nWrote {OUT}")


if __name__ == "__main__":
    main()
