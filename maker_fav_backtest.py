"""Backtest the FAVORITES-maker variant before arming it. READ-ONLY.

Whelan + our calibration say favorites are underpriced — but the maker question is whether
you actually FILL them (or they run away) and KEEP the premium net of adverse selection.
For each weather between-bucket, rest a bid ~4h pre-close; it fills if a later candle's
traded low reaches it. Compare bands (cheap 10-40 = current loop, mid, FAV 75-93):
  fill rate · win% of FILLED vs UNFILLED (filled<unfilled = adverse selection) · maker EV.
Per-bucket (fill once + hold to settle), maker fee = 1/4 taker. Coarse candle model.
"""
from __future__ import annotations
import glob, json, math, statistics as st
import pavlov_agent_settle as pas
import paths

CACHE = str(paths.REPORTS / "kalshi_history")
SERIES = tuple(pas.CITY_SERIES.values())
T_H = 4
BANDS = [("cheap 10-40 (current loop)", 10, 40), ("mid 40-75", 40, 75), ("FAV 75-93", 75, 93)]


def cents(d, *path):
    cur = d
    for k in path:
        cur = (cur or {}).get(k) if isinstance(cur, dict) else None
    try:
        return round(float(cur) * 100) if cur is not None else None
    except (TypeError, ValueError):
        return None


def maker_fee(b):
    P = b / 100.0
    return 0.25 * 7.0 * P * (1 - P)


def main():
    rows = []   # (bid, won, filled)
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
            if bid is None or not (1 <= bid <= 98):
                continue
            et = entry.get("end_period_ts", 0)
            filled = any(cents(c, "price", "low_dollars") is not None
                         and cents(c, "price", "low_dollars") <= bid
                         and c.get("end_period_ts", 0) > et for c in cs)
            rows.append((bid, m["result"] == "yes", filled))

    print(f"weather buckets: {len(rows)}\n")
    print(f"{'band':<26}{'N':>5}{'fill%':>7}{'winFILL':>9}{'winUNFL':>9}{'makerEV':>9}{'sigma':>7}")
    for label, lo, hi in BANDS:
        pool = [r for r in rows if lo <= r[0] < hi]
        if not pool:
            print(f"{label:<26} none"); continue
        filled = [r for r in pool if r[2]]
        unf = [r for r in pool if not r[2]]
        fr = 100 * len(filled) / len(pool)
        wf = 100 * sum(r[1] for r in filled) / len(filled) if filled else float("nan")
        wu = 100 * sum(r[1] for r in unf) / len(unf) if unf else float("nan")
        pls = [((100 - r[0]) - maker_fee(r[0])) if r[1] else -r[0] for r in filled]
        ev = st.mean(pls) if pls else float("nan")
        sd = st.pstdev(pls) if len(pls) > 1 else 0
        sig = ev / (sd / math.sqrt(len(pls))) if sd else 0
        print(f"{label:<26}{len(pool):>5}{fr:>6.0f}%{wf:>8.0f}%{wu:>8.0f}%{ev:>+8.1f}c{sig:>+7.1f}")
    print("\nfilled<unfilled win% = adverse selection (you fill the failing ones).")
    print("maker EV = per filled bucket, held to settlement, 1/4 taker fee.")


if __name__ == "__main__":
    main()
