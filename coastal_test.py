"""Is the LA win recreatable? Test buying the favorite bucket ~8h pre-close and holding,
split by LOW-variance coastal cities (LA/SF/Seattle) vs HIGH-variance desert (PHX/LAS/
OKC/DEN). If predictability were exploitable, coastal favorite-buys would be +EV. READ-ONLY.
"""
from __future__ import annotations
import glob, json, math, statistics as st
import pavlov_agent_settle as pas
import paths

CACHE = str(paths.REPORTS / "kalshi_history")
CS = pas.CITY_SERIES
COASTAL = [CS[c] for c in ("LA", "San Francisco", "Seattle") if c in CS]
DESERT = [CS[c] for c in ("Phoenix", "Las Vegas", "OKC", "Denver") if c in CS]
T_H = 8


def cents(d, *path):
    cur = d
    for k in path:
        cur = (cur or {}).get(k) if isinstance(cur, dict) else None
    try:
        return round(float(cur) * 100) if cur is not None else None
    except (TypeError, ValueError):
        return None


def taker_fee(p):
    return math.ceil(7.0 * (p / 100.0) * (1 - p / 100.0))


def collect(series_list):
    rows = []
    for f in glob.glob(CACHE + r"\*\*.json"):
        try:
            ev = json.load(open(f, encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        ms = [m for m in (ev.get("markets") or [])
              if m.get("strike_type") == "between"
              and m.get("ticker", "").startswith(tuple(series_list))
              and m.get("result") in ("yes", "no") and m.get("candles")]
        if not ms:
            continue
        close = max((c.get("end_period_ts", 0) for m in ms for c in m["candles"]), default=0)
        if not close:
            continue
        # favorite bucket = highest yes_bid at the entry candle (close-8h)
        best = None
        for m in ms:
            entry = None
            for c in sorted(m["candles"], key=lambda x: x.get("end_period_ts", 0)):
                if c.get("end_period_ts", 0) <= close - T_H * 3600:
                    entry = c
            if entry is None:
                continue
            bidv = cents(entry, "yes_bid", "close_dollars")
            askv = cents(entry, "yes_ask", "close_dollars")
            if bidv is None or askv is None:
                continue
            if best is None or bidv > best[1]:
                best = (m, bidv, askv, m["result"] == "yes")
        if best is None:
            continue
        m, bidv, askv, won = best
        if not (0 < askv < 100):
            continue
        rows.append({"ask": askv, "won": won,
                     "pl": (100 - askv - taker_fee(askv)) if won else -askv})
    return rows


def summ(label, rows):
    if not rows:
        print(f"{label}: none"); return
    n = len(rows)
    wr = 100 * sum(r["won"] for r in rows) / n
    ev = st.mean(r["pl"] for r in rows)
    sd = st.pstdev(r["pl"] for r in rows) if n > 1 else 0
    sig = ev / (sd / math.sqrt(n)) if sd else 0
    print(f"{label:<28} N={n:<4} fav-win {wr:>4.0f}%  avg ask {st.mean(r['ask'] for r in rows):>4.0f}c  "
          f"EV {ev:>+6.1f}c  ({sig:>+4.1f} sigma)")


if __name__ == "__main__":
    print("Buy the favorite bucket 8h pre-close, hold to settle:\n")
    summ("COASTAL (LA/SF/Seattle)", collect(COASTAL))
    summ("DESERT (PHX/LAS/OKC/DEN)", collect(DESERT))
    print("\n+EV in coastal = predictability is exploitable. ~0/neg = market already prices it.")
