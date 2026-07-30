"""Backtest a PROFIT-ONLY / take-profit model on the live peak signals. READ-ONLY.

Idea under test: buy the signal bucket at the fire-time ask, then SELL into the bid as
soon as you're up X cents (lock profit, never hold into the 0/100 settlement gap). If the
bid never reaches entry+X, you're stuck holding to settlement (win 100 / lose 0).

For each settled live signal we pull the intraday candle path after the signal, record
the MAX bid reached afterward (best exit available) and the settlement, then simulate
several take-profit thresholds vs plain HOLD. Exit crosses the spread (sell at bid);
~2c round-trip friction assumed. This tests whether capping winners to dodge the gap
actually beats holding -- or whether the asymmetry (losers still settle ~0) kills it.
"""
import json, math, statistics as st
import latency_test as lt
import paths

FRICTION = 2          # round-trip spread/fee cost on a taken-profit exit (cents)
TP_LEVELS = [3, 5, 10, 15, 20, 30]


def main():
    rows = [json.loads(l) for l in open(paths.REPORTS / "realtime-peak-paper.jsonl", encoding="utf-8")
            if l.strip()]
    sigs = [r for r in rows if r.get("won") is not None and r.get("ask") is not None]
    recs = []
    for r in sigs:
        entry = r["ask"]
        sig = r.get("sig_obs_ts") or 0
        try:
            cs = lt.pull_1min_candles(r["series"], r["ticker"], sig, sig + 6 * 3600)
        except Exception:
            cs = []
        max_bid = None
        for c in cs:
            b = lt.cents(c, "yes_bid")
            if b is not None and (max_bid is None or b > max_bid):
                max_bid = b
        settle_pl = (100 - entry) if r["won"] else -entry
        recs.append({"entry": entry, "won": r["won"], "max_bid": max_bid, "settle_pl": settle_pl})
    n = len(recs)
    have = [r for r in recs if r["max_bid"] is not None]
    print(f"live signals: {n}  (intraday path available for {len(have)})\n")

    def summ(label, pls):
        ev = st.mean(pls)
        sd = st.pstdev(pls) if len(pls) > 1 else 0
        sig = ev / (sd / math.sqrt(len(pls))) if sd else 0
        print(f"  {label:<26} EV {ev:>+6.1f}c  sigma {sig:>+4.1f}  tot ${sum(pls)/100:>+5.2f}")

    print("HOLD baseline (settle to 0/100):")
    summ("hold", [r["settle_pl"] for r in have])
    print("\nTAKE-PROFIT: sell at entry+X if the bid ever reaches it, else hold to settle:")
    for tp in TP_LEVELS:
        pls = []
        for r in have:
            if r["max_bid"] is not None and r["max_bid"] >= r["entry"] + tp:
                pls.append(tp - FRICTION)            # locked the profit, paid friction
            else:
                pls.append(r["settle_pl"])           # never hit TP -> stuck holding
        hit = sum(1 for r in have if r["max_bid"] is not None and r["max_bid"] >= r["entry"] + tp)
        print(f"  [+{tp}c] hit {hit}/{len(have)}", end="")
        summ("", pls)


if __name__ == "__main__":
    main()
