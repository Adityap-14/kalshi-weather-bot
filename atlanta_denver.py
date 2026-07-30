"""Chase the Atlanta/Denver 'market under-prices heat' hint with ~60 days. READ-ONLY.

The N=9 forecast test flagged Atlanta (+1.2F) and Denver (+1.4F) market residuals.
Retest on the ~60-day candle cache (largely independent days). Two checks per city:
  1. BIAS: does the actual settled high come in ABOVE the market's morning-implied
     high? (implied high = ask-weighted mean of bucket midpoints, ~12h pre-close)
  2. TRADEABLE: buy the bucket ABOVE the favorite at the morning ask -> net EV,
     train/test split. (If the market under-prices heat, this should be +EV.)
"""

from __future__ import annotations

import glob
import json
import statistics as st

import big_backtest as bb

CACHE = r"C:\Reports\PurpleSalmon\kalshi_history"
CITIES = {"Atlanta": "KXHIGHTATL", "Denver": "KXHIGHDEN"}
H = 12


def analyze(series):
    resid = []          # (actual_mid - implied_high)
    above = []          # (net, win, date) for buy-one-above-favorite
    for f in glob.glob(f"{CACHE}\\{series}\\*.json"):
        try:
            ev = json.load(open(f, encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        ms = [m for m in ev["markets"] if m.get("strike_type") == "between"
              and m.get("floor_strike") is not None]
        ct = bb.close_ts(ev["markets"])
        if ct is None or len(ms) < 3:
            continue
        ms.sort(key=lambda m: m["floor_strike"])
        target = ct - H * 3600
        asks = [bb.ask_bid_at(m.get("candles") or [], target)[0] for m in ms]
        valid = [(i, a) for i, a in enumerate(asks) if a is not None and 0 < a < 100]
        if len(valid) < 2:
            continue
        # market-implied high = ask-weighted mean of bucket mids
        tot = sum(a for _, a in valid)
        implied = sum((a / tot) * ((ms[i]["floor_strike"] + ms[i]["cap_strike"]) / 2)
                      for i, a in valid)
        win = [m for m in ms if m.get("result") == "yes"]
        if len(win) == 1:
            wmid = (win[0]["floor_strike"] + win[0]["cap_strike"]) / 2
            resid.append(wmid - implied)
        # tradeable: one above favorite
        fi = max(valid, key=lambda x: x[1])[0]
        j = fi + 1
        if j < len(ms) and asks[j] is not None and 0 < asks[j] < 100:
            w = ms[j].get("result") == "yes"
            above.append(((100 if w else 0) - asks[j] - bb.fee_cents(asks[j]), w, ev.get("event", "")))
    return resid, above


def agg(rows):
    n = len(rows)
    if not n:
        return (0, 0.0, 0.0)
    return (n, 100 * sum(1 for r in rows if r[1]) / n, sum(r[0] for r in rows) / n)


def main():
    L = ["# Atlanta / Denver — 'market under-prices heat' retest (~60 days)", ""]
    for city, series in CITIES.items():
        resid, above = analyze(series)
        L.append(f"## {city} ({series})")
        if resid:
            m = st.mean(resid); sd = st.pstdev(resid) if len(resid) > 1 else 0
            se = sd / (len(resid) ** 0.5) if resid else 0
            L.append(f"- BIAS: actual high − market-implied high = **{m:+.2f}°F** "
                     f"(N={len(resid)}, SE±{se:.2f}). Positive = market under-prices heat.")
        # tradeable, train/test by event date
        above_d = sorted(above, key=lambda r: r[2]); mid = len(above_d) // 2
        for name, rows in [("ALL", above), ("TRAIN", above_d[:mid]), ("TEST", above_d[mid:])]:
            n, wr, ev = agg(rows)
            L.append(f"- buy-above-favorite {name}: N={n}, win {wr:.0f}%, EV {ev:+.1f}¢")
        L.append("")
    L.append("## Read")
    L.append("Edge is real only if BIAS is clearly >0 (beyond ~2×SE) AND buy-above-favorite "
             "EV is positive in BOTH train and test. Otherwise the N=9 hint was noise.")
    out = r"C:\Reports\PurpleSalmon\atlanta-denver-report.md"
    open(out, "w", encoding="utf-8").write("\n".join(L))
    print("\n".join(L).replace("°", "deg").replace("±", "+/-").replace("−", "-").replace("¢", "c").replace("×", "x").encode("ascii", "replace").decode())
    print(f"\nWrote {out}")


if __name__ == "__main__":
    main()
