"""Test the research claim: do BROAD MACRO contracts (FX/rates) have less maker adverse
selection than single-name WEATHER? Same fill model as maker_fav_backtest. READ-ONLY.

For each between-bucket: rest a bid ~4h pre-close; fills if a later candle low reaches it;
hold to settle; maker fee 1/4 taker. Compare WEATHER (KXHIGH*) vs MACRO (EURUSD/USDJPY/
TNOTE). Key signals: adverse-selection gap (win% UNFILLED - FILLED, smaller=better),
maker EV, avg spread (broad macro should be tighter). Coarse candle model.
"""
from __future__ import annotations
import glob, json, math, statistics as st
import paths

CACHE = str(paths.REPORTS / "kalshi_history")
MACRO = ("KXEURUSD", "KXUSDJPY", "KXTNOTED")
T_H = 4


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


def collect():
    wx, mc = [], []
    for f in glob.glob(CACHE + r"\*\*.json"):
        try:
            ev = json.load(open(f, encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        for m in ev.get("markets") or []:
            tk = m.get("ticker", "")
            isw = tk.startswith("KXHIGH")
            ism = tk.startswith(MACRO)
            if not (isw or ism):
                continue
            if (m.get("strike_type") != "between" or m.get("result") not in ("yes", "no")
                    or not m.get("candles")):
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
            if bid is None or ask is None or not (1 <= bid <= 98) or ask <= bid:
                continue
            et = entry.get("end_period_ts", 0)
            filled = any(cents(c, "price", "low_dollars") is not None
                         and cents(c, "price", "low_dollars") <= bid
                         and c.get("end_period_ts", 0) > et for c in cs)
            rec = (bid, ask - bid, m["result"] == "yes", filled)
            (wx if isw else mc).append(rec)
    return wx, mc


def report(label, rows):
    if not rows:
        print(f"{label}: none"); return
    n = len(rows)
    filled = [r for r in rows if r[3]]
    unf = [r for r in rows if not r[3]]
    fr = 100 * len(filled) / n
    wf = 100 * sum(r[2] for r in filled) / len(filled) if filled else float("nan")
    wu = 100 * sum(r[2] for r in unf) / len(unf) if unf else float("nan")
    spread = st.mean(r[1] for r in rows)
    pls = [((100 - r[0]) - maker_fee(r[0])) if r[2] else -r[0] for r in filled]
    ev = st.mean(pls) if pls else float("nan")
    sd = st.pstdev(pls) if len(pls) > 1 else 0
    sig = ev / (sd / math.sqrt(len(pls))) if sd else 0
    print(f"{label:<22} N={n:<5} spread {spread:>3.0f}c  fill {fr:>3.0f}%  "
          f"win FILL {wf:>3.0f}% vs UNFILL {wu:>3.0f}%  (gap {wu-wf:>3.0f})  "
          f"maker EV {ev:>+6.1f}c ({sig:>+4.1f}sig)")


if __name__ == "__main__":
    wx, mc = collect()
    print("smaller win-gap + tighter spread + less-negative EV = less adverse selection\n")
    report("WEATHER (single-name)", wx)
    report("MACRO (FX/rates)", mc)
