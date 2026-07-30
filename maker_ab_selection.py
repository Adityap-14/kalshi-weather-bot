"""A vs B maker SELECTION test: do filled bids win LESS than unfilled (adverse selection)?
And is B (signal-favored buckets) better or worse than A (all weather) on that? READ-ONLY.

For each weather between-bucket: rest a bid 4h pre-close at the prevailing bid; it FILLS
if a later candle's traded low reaches it (a seller crossed down to us). Then compare,
for A (all) and B (signal-favored): fill rate, win% of FILLED vs UNFILLED buckets (filled
< unfilled = adverse selection / fill-the-weak-miss-the-strong), and per-fill maker EV.
Candle model is coarse (the live probe is the real arbiter) — this shows direction.
"""
from __future__ import annotations
import glob, json, math, statistics as st
import pavlov_agent_settle as pas
import paths

CACHE = str(paths.REPORTS / "kalshi_history")
SERIES = tuple(pas.CITY_SERIES.values())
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


def signal_tickers():
    out = set()
    for name, base in (("peak-signals.jsonl", True), ("pavlov-favorite-leg.jsonl", False)):
        p = paths.REPORTS / name
        if not p.exists():
            continue
        for ln in p.read_text(encoding="utf-8").splitlines():
            if not ln.strip():
                continue
            try:
                r = json.loads(ln)
            except json.JSONDecodeError:
                continue
            if base and r.get("variant", "base") != "base":
                continue
            if r.get("ticker"):
                out.add(r["ticker"])
    return out


def main():
    sig = signal_tickers()
    rows = []   # one per bucket: (signal, won, filled, fill_px)
    for f in glob.glob(CACHE + r"\*\*.json"):
        try:
            ev = json.load(open(f, encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        for m in ev.get("markets") or []:
            tk = m.get("ticker", "")
            if (m.get("strike_type") != "between" or not tk.startswith(SERIES)
                    or m.get("result") not in ("yes", "no")):
                continue
            cs = sorted(m.get("candles") or [], key=lambda x: x.get("end_period_ts", 0))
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
            if bid is None or not (3 <= bid <= 96):
                continue
            et = entry.get("end_period_ts", 0)
            filled = any(cents(c, "price", "low_dollars") is not None
                         and cents(c, "price", "low_dollars") <= bid
                         and c.get("end_period_ts", 0) > et for c in cs)
            rows.append((tk in sig, m["result"] == "yes", filled, bid))

    def block(label, pool):
        n = len(pool)
        if not n:
            print(f"{label}: no buckets"); return
        filled = [r for r in pool if r[2]]
        unf = [r for r in pool if not r[2]]
        fr = 100 * len(filled) / n
        wf = 100 * sum(r[1] for r in filled) / len(filled) if filled else float("nan")
        wu = 100 * sum(r[1] for r in unf) / len(unf) if unf else float("nan")
        pls = [((100 - r[3]) - maker_fee(r[3])) if r[1] else -r[3] for r in filled]
        ev = st.mean(pls) if pls else float("nan")
        sd = st.pstdev(pls) if len(pls) > 1 else 0
        sigma = ev / (sd / math.sqrt(len(pls))) if sd else 0
        print(f"\n{label}  (buckets {n})")
        print(f"  fill rate {fr:.0f}%   win% FILLED {wf:.0f}%  vs  UNFILLED {wu:.0f}%  "
              f"(filled<unfilled = adverse selection)")
        print(f"  maker EV on fills {ev:+.1f}c  ({sigma:+.1f} sigma)")

    block("A — all weather buckets", rows)
    block("B — signal-favored buckets", [r for r in rows if r[0]])
    block("(contrast) non-signal", [r for r in rows if not r[0]])
    print("\nadverse selection = you fill the weakening buckets and miss the winners; "
          "lower 'win% FILLED vs UNFILLED' gap is better.")


if __name__ == "__main__":
    main()
