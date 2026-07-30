"""'Avoid common losers' test: does filtering the favorite by model-disagreement help?

Idea: trade the market favorite, but SKIP the predictable losers. Principled loser
signal = forecast DISAGREEMENT (spread among ECMWF/GFS/ICON/GEM). On high-spread days
the high is uncertain -> favorite more likely wrong. IF the market under-prices that
uncertainty, the favorite is a 'common loser' on high-spread days -> skip them.

Test: favorite net EV conditioned on model-spread tercile, with train/test. If
low-spread favorites are +EV and high-spread are very -EV, filtering works. If every
tercile is ~-vig (calibrated), the market already prices disagreement -> no edge.
ONE feature only (no kitchen-sink), checked OOS, to avoid overfitting.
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
    """date -> spread (max-min) of the 4 model highs."""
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
                a, _ = bb.ask_bid_at(m.get("candles") or [], t)
                if a is not None and 0 < a < 100 and (best is None or a > best[1]):
                    best = (m, a)
            if best is None:
                continue
            fav, ask = best
            won = fav.get("result") == "yes"
            rows.append({"spread": spread[date], "ask": ask, "won": won,
                         "net": (100 if won else 0) - ask - bb.fee_cents(ask),
                         "date": date})
    report(rows)


def agg(rows):
    n = len(rows)
    if not n:
        return (0, 0, 0, 0.0)
    return (n, st.mean(r["ask"] for r in rows), 100 * sum(r["won"] for r in rows) / n,
            st.mean(r["net"] for r in rows))


def main_terciles(rows):
    sp = sorted(r["spread"] for r in rows)
    lo, hi = sp[len(sp) // 3], sp[2 * len(sp) // 3]
    return lo, hi


def report(rows):
    n = len(rows)
    L = ["# 'Avoid Common Losers': favorite filtered by model disagreement", ""]
    if not n:
        open(r"C:\Reports\PurpleSalmon\favorite-filter-report.md", "w").write("no data"); print("no data"); return
    lo, hi = main_terciles(rows)
    def band(r):
        return "LOW-spread" if r["spread"] <= lo else ("HIGH-spread" if r["spread"] > hi else "MID")
    L.append(f"City-days: {n}. Model-spread terciles: low<= {lo:.1f}F, high> {hi:.1f}F.")
    L.append("")
    L.append("| Disagreement | N | Fav avg price | Fav win% | Fav Net EV ¢ |")
    L.append("|--------------|---|---------------|----------|--------------|")
    for tag in ["LOW-spread", "MID", "HIGH-spread"]:
        nb, pr, wr, ev = agg([r for r in rows if band(r) == tag])
        L.append(f"| {tag} | {nb} | {pr:.0f} | {wr:.0f}% | {ev:+.1f} |")
    L.append("")
    # OOS check on the filter "trade only LOW-spread"
    rd = sorted(rows, key=lambda r: r["date"]); mid = n // 2
    for nm, rs in [("TRAIN", rd[:mid]), ("TEST", rd[mid:])]:
        low = [r for r in rs if r["spread"] <= lo]
        nb, pr, wr, ev = agg(low)
        L.append(f"- {nm}: trade only LOW-spread favorites -> N={nb}, win {wr:.0f}%, EV {ev:+.1f}¢")
    L.append("")
    L.append("## Read")
    L.append("Filter works only if LOW-spread favorites are clearly +EV (and HIGH-spread "
             "much worse) in BOTH train and test. If all terciles ~ same -vig, the market "
             "already prices disagreement -> avoiding 'losers' just avoids cheaper bets, "
             "no edge.")
    open(r"C:\Reports\PurpleSalmon\favorite-filter-report.md", "w", encoding="utf-8").write("\n".join(L))
    print("\n".join(L).replace("¢", "c").replace("−", "-").replace("->", "->").encode("ascii", "replace").decode())
    print("\nWrote favorite-filter-report.md")


if __name__ == "__main__":
    main()
