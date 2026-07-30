"""DOOR 2 — maker-fill backtest. Does resting bids (capturing spread) beat taking? READ-ONLY.

A maker buys at the BID instead of paying the ASK. But adverse selection: a passive
bid disproportionately fills when the price is ticking DOWN to it (sellers hitting
you as the bucket weakens), and MISSES when the price rises away (the winners walk).
So we bound the answer:
  - OPTIMISTIC: you fill every two-sided bucket at its bid (no adverse selection).
  - ADVERSE-FILL: you only fill when the bid ticked down after you rested (the
    realistic fills) — and we show the 'risers you'd have missed' for contrast.
Held to settlement. Maker fee = 25% of taker. Compares to the taker (buy-at-ask) P&L.
"""
from __future__ import annotations
import glob, json, statistics as st, math
from collections import defaultdict
import big_backtest as bb

CACHE = r"C:\Reports\PurpleSalmon\kalshi_history"
T_H = 8          # rest the bid 8h pre-close (liquid window)
LATER_H = 6      # look 2h later to classify fill direction
MIN_SPREAD = 2   # need a real spread to capture
BANDS = [(3,20),(20,40),(40,60),(60,80),(80,97)]


def maker_fee(b):   # cents; 25% of taker, fractional (rounding caveat noted separately)
    P = b / 100.0
    return 0.25 * 7.0 * P * (1 - P)


def taker_fee(p):
    return math.ceil(7.0 * (p/100.0) * (1 - p/100.0))


def main():
    rows = []
    for f in glob.glob(CACHE + r"\*\*.json"):
        try: ev = json.load(open(f, encoding="utf-8"))
        except (json.JSONDecodeError, OSError): continue
        ms = ev["markets"]; ct = bb.close_ts(ms)
        if not ct: continue
        for m in ms:
            if m.get("strike_type") != "between" or m.get("floor_strike") is None:
                continue
            cs = m.get("candles") or []
            ask, bid = bb.ask_bid_at(cs, ct - T_H*3600)
            _, bid_later = bb.ask_bid_at(cs, ct - LATER_H*3600)
            if None in (ask, bid) or not (0 < bid < ask < 100):
                continue
            spread = ask - bid
            if spread < MIN_SPREAD or bid < 3:
                continue
            payout = 100 if m.get("result") == "yes" else 0
            drift = (bid_later - bid) if bid_later is not None else 0
            rows.append({"bid": bid, "ask": ask, "spread": spread, "payout": payout,
                         "drift": drift,
                         "maker_pl": payout - bid - maker_fee(bid),
                         "taker_pl": payout - ask - taker_fee(ask)})
    n = len(rows)
    if not n:
        print("no two-sided buckets"); return
    print(f"Two-sided buckets (spread>={MIN_SPREAD}, bid>=3, {T_H}h pre-close): {n}")
    print(f"avg spread {st.mean(r['spread'] for r in rows):.1f}c\n")

    def ev(rows, key):
        return st.mean(r[key] for r in rows) if rows else float('nan')

    adverse = [r for r in rows if r["drift"] <= -1]    # bid ticked down -> you got filled
    risers  = [r for r in rows if r["drift"] >= 1]     # bid rose -> your resting bid likely MISSED
    flat    = [r for r in rows if -1 < r["drift"] < 1]
    print(f"{'scenario':<34}{'N':>6}{'maker EV(bid)':>15}{'taker EV(ask)':>15}")
    print(f"{'OPTIMISTIC: fill all at bid':<34}{n:>6}{ev(rows,'maker_pl'):>+14.1f}c{ev(rows,'taker_pl'):>+14.1f}c")
    print(f"{'  of which: bid ticked DOWN (filled)':<34}{len(adverse):>6}{ev(adverse,'maker_pl'):>+14.1f}c{'':>15}")
    print(f"{'  bid FLAT (likely filled)':<34}{len(flat):>6}{ev(flat,'maker_pl'):>+14.1f}c")
    print(f"{'  bid ROSE (likely MISSED, the winners)':<34}{len(risers):>6}{ev(risers,'maker_pl'):>+14.1f}c")
    real = adverse + flat
    print(f"\nREALISTIC maker fills (down+flat, miss the risers): N={len(real)} "
          f"EV {ev(real,'maker_pl'):+.1f}c")
    print(f"  vs OPTIMISTIC (fill everything): {ev(rows,'maker_pl'):+.1f}c")
    print(f"  vs TAKER (buy at ask): {ev(rows,'taker_pl'):+.1f}c")

    print("\nBy price band (REALISTIC fills = down+flat):")
    print(f"  {'band':<10}{'N':>5}{'spread':>8}{'makerEV':>9}{'takerEV':>9}")
    g = defaultdict(lambda: defaultdict(list))
    for r in rows:
        for lo,hi in BANDS:
            if lo <= r["bid"] < hi:
                g[(lo,hi)]["all"].append(r)
                if r["drift"] < 1: g[(lo,hi)]["real"].append(r)
    for (lo,hi) in BANDS:
        a = g[(lo,hi)]["real"]; al = g[(lo,hi)]["all"]
        if len(a) >= 10:
            print(f"  {lo}-{hi:<6}{len(a):>5}{st.mean(r['spread'] for r in al):>7.1f}c"
                  f"{ev(a,'maker_pl'):>+8.1f}c{ev(al,'taker_pl'):>+8.1f}c")
    print("\nNote: maker fee here is fractional (0.25x taker). Kalshi rounds per-order; "
          "real maker fee may round to ~0-1c. Adverse selection modeled coarsely (hourly "
          "drift); a 1-min fill model would sharpen it. This is the bound, not the verdict.")


if __name__ == "__main__":
    main()
