"""Backtest SELLING longshot offers (edge-aligned FL harvest) vs BUYING them (current loop).
READ-ONLY. The user's point: makers harvest the FL premium by SELLING overpriced longshots
into retail buy-flow, not buying them.

Per between-bucket, entry candle ~close-4h:
  BUY  (current): rest bid at prevailing bid; fills if a later candle LOW <= bid (seller hits).
                  P&L = outcome - bid.
  SELL (proposed): rest offer at prevailing ask; fills if a later candle HIGH >= ask (buyer lifts).
                  P&L = ask - outcome.   (sold YES, owe 100 if it settles yes)
outcome = 100 if result yes else 0. maker fee 1/4 taker. Focus on LONGSHOTS (cheap).
Adverse-selection check on SELL side: do the offers that get LIFTED win MORE (you eat -86)
than the ones that don't? (filled win% >> unfilled = lifted-by-informed = toxic.)
"""
from __future__ import annotations
import glob, json, math, statistics as st
import pavlov_agent_settle as pas
import paths

CACHE = str(paths.REPORTS / "kalshi_history")
SERIES = tuple(pas.CITY_SERIES.values())
T_H = 4
BANDS = [("longshot 3-15", 3, 15), ("longshot 15-30", 15, 30), ("mid 30-55", 30, 55)]


def cents(d, *path):
    cur = d
    for k in path:
        cur = (cur or {}).get(k) if isinstance(cur, dict) else None
    try:
        return round(float(cur) * 100) if cur is not None else None
    except (TypeError, ValueError):
        return None


def fee(p):
    P = p / 100.0
    return 0.25 * 7.0 * P * (1 - P)


def main():
    rows = []   # (bid, ask, won, buy_fill, sell_fill)
    for f in glob.glob(CACHE + r"\*\*.json"):
        try:
            ev = json.load(open(f, encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        for m in ev.get("markets") or []:
            if (m.get("strike_type") != "between" or not m.get("ticker", "").startswith(SERIES)
                    or m.get("result") not in ("yes", "no") or not m.get("candles")):
                continue
            cs = sorted(m["candles"], key=lambda x: x.get("end_period_ts", 0))
            if len(cs) < 3:
                continue
            close = cs[-1].get("end_period_ts", 0)
            entry = None
            for c in cs:
                if c.get("end_period_ts", 0) <= close - T_H * 3600:
                    entry = c
            if entry is None:
                continue
            bid = cents(entry, "yes_bid", "open_dollars")
            ask = cents(entry, "yes_ask", "open_dollars")
            if bid is None or ask is None or ask <= bid or not (1 <= bid and ask <= 99):
                continue
            et = entry.get("end_period_ts", 0)
            later = [c for c in cs if c.get("end_period_ts", 0) > et]
            buy_fill = any((cents(c, "price", "low_dollars") or 999) <= bid for c in later)
            sell_fill = any((cents(c, "price", "high_dollars") or -1) >= ask for c in later)
            rows.append((bid, ask, m["result"] == "yes", buy_fill, sell_fill))

    print(f"buckets: {len(rows)}\n")
    print("SELL longshot OFFERS (edge-aligned) vs BUY longshot BIDS (current loop):\n")
    print(f"{'band (by ask)':<18}{'N':>5}  | {'SELL fill%':>10}{'EV':>8}{'winFILL':>8} | {'BUY fill%':>10}{'EV':>8}")
    for label, lo, hi in BANDS:
        pool = [r for r in rows if lo <= r[1] < hi]
        if not pool:
            continue
        sf = [r for r in pool if r[4]]
        bf = [r for r in pool if r[3]]
        sell_ev = st.mean((r[1] - (100 if r[2] else 0)) - fee(r[1]) for r in sf) if sf else float("nan")
        buy_ev = st.mean(((100 if r[2] else 0) - r[0]) - fee(r[0]) for r in bf) if bf else float("nan")
        sfw = 100 * sum(r[2] for r in sf) / len(sf) if sf else float("nan")
        print(f"{label:<18}{len(pool):>5}  | {100*len(sf)/len(pool):>9.0f}%{sell_ev:>+7.1f}c{sfw:>7.0f}% | "
              f"{100*len(bf)/len(pool):>9.0f}%{buy_ev:>+7.1f}c")
    # adverse selection on SELL: filled win% vs unfilled win%, longshots only
    ls = [r for r in rows if r[1] < 30]
    sf = [r for r in ls if r[4]]; su = [r for r in ls if not r[4]]
    if sf and su:
        print(f"\nSELL adverse selection (longshots <30c): lifted offers win "
              f"{100*sum(r[2] for r in sf)/len(sf):.0f}% vs un-lifted {100*sum(r[2] for r in su)/len(su):.0f}% "
              f"(lifted>>un = you sell exactly the ones about to win = toxic)")
    print("\nSELL EV>0 = harvesting the FL premium. Watch fill% (does retail lift?) + adverse selection.")


if __name__ == "__main__":
    main()
