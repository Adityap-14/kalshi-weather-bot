"""Fade the OVERPRICED favorite on high-disagreement days. READ-ONLY.

favorite_filter found: on high model-spread days the favorite is priced ~51c but wins
~45% (overpriced ~6pts). Avoiding it stays -EV (you still buy overpriced favorites).
To PROFIT from a known-overpriced favorite you FADE it: buy NO at the real cost
(100 - favorite_bid). Test net EV of fading the favorite on HIGH-spread days, train/test.
If +EV both halves -> first real conditional edge. If the bid-ask spread eats the 6pts
-> dead like the unconditional mid-fade (-0.7c).
"""

from __future__ import annotations

import glob
import json
import statistics as st
import time

import requests

import big_backtest as bb
from superior_forecast import CITIES, OM, MODELS, START, END, datecode_to_date

H = 12


def pull_spread(lat, lon):
    try:
        r = requests.get(OM, params={"latitude": lat, "longitude": lon,
                                     "start_date": START, "end_date": END,
                                     "daily": "temperature_2m_max",
                                     "temperature_unit": "fahrenheit",
                                     "timezone": "auto", "models": MODELS}, timeout=40)
        d = r.json().get("daily", {}) if r.status_code < 400 else {}
    except requests.RequestException:
        return {}
    times = d.get("time", []); out = {}
    for i, t in enumerate(times):
        vals = [d[k][i] for k in d if k.startswith("temperature_2m_max") and d[k][i] is not None]
        if len(vals) >= 3:
            out[t] = max(vals) - min(vals)
    return out


def main():
    rows = []
    for city, (lat, lon, series) in CITIES.items():
        spread = pull_spread(lat, lon); time.sleep(0.3)
        if not spread:
            continue
        for f in glob.glob(rf"C:\Reports\PurpleSalmon\kalshi_history\{series}\*.json"):
            try:
                ev = json.load(open(f, encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                continue
            date = datecode_to_date(ev.get("event", ""))
            if date not in spread:
                continue
            ms = [m for m in ev["markets"] if m.get("strike_type") == "between"
                  and m.get("floor_strike") is not None]
            ct = bb.close_ts(ev["markets"])
            if ct is None or len(ms) < 3:
                continue
            t = ct - H * 3600
            best = None
            for m in ms:
                a, b = bb.ask_bid_at(m.get("candles") or [], t)
                if a is not None and b is not None and 0 < a < 100 and (best is None or a > best[1]):
                    best = (m, a, b)
            if best is None:
                continue
            fav, ask, bid = best
            won = fav.get("result") == "yes"
            no_cost = 100 - bid          # fade: buy NO at the bid-derived cost
            if not (0 < no_cost < 100):
                continue
            fade_net = (100 if not won else 0) - no_cost - bb.fee_cents(no_cost)
            rows.append({"spread": spread[date], "won": won, "fade_net": fade_net,
                         "no_cost": no_cost, "date": date})
    report(rows)


def agg(rows):
    n = len(rows)
    if not n:
        return (0, 0, 0.0)
    return (n, 100 * sum(1 for r in rows if not r["won"]) / n, st.mean(r["fade_net"] for r in rows))


def report(rows):
    n = len(rows)
    L = ["# Fade the favorite on high-disagreement days", ""]
    if not n:
        open(r"C:\Reports\PurpleSalmon\favorite-fade-report.md","w").write("no data"); print("no data"); return
    sp = sorted(r["spread"] for r in rows); hi = sp[2 * len(sp) // 3]
    high = [r for r in rows if r["spread"] > hi]
    L.append(f"City-days: {n}. HIGH-spread = > {hi:.1f}F (top tercile, N={len(high)}).")
    L.append("Fade = buy NO on the favorite at cost 100−bid, settle.")
    L.append("")
    nb, nowin, ev = agg(high)
    L.append(f"- HIGH-spread fade ALL: N={nb}, NO-win {nowin:.0f}%, avg NO cost "
             f"{st.mean(r['no_cost'] for r in high):.0f}c, **Net EV {ev:+.1f}¢**")
    hd = sorted(high, key=lambda r: r["date"]); m = len(hd) // 2
    for nm, rs in [("TRAIN", hd[:m]), ("TEST", hd[m:])]:
        nb, nw, ev = agg(rs)
        L.append(f"- {nm}: N={nb}, NO-win {nw:.0f}%, Net EV {ev:+.1f}¢")
    # also all-days fade for contrast
    nb, nw, ev = agg(rows)
    L.append(f"- (all days fade, contrast): N={nb}, Net EV {ev:+.1f}¢")
    L.append("")
    L.append("## Read")
    L.append("Net EV clearly >0 in TRAIN and TEST = real conditional fade edge. ~0 or "
             "negative = the bid-ask spread ate the 6-pt overpricing, like the "
             "unconditional fade.")
    open(r"C:\Reports\PurpleSalmon\favorite-fade-report.md", "w", encoding="utf-8").write("\n".join(L))
    print("\n".join(L).replace("¢", "c").replace("−", "-").encode("ascii", "replace").decode())
    print("\nWrote favorite-fade-report.md")


if __name__ == "__main__":
    main()
