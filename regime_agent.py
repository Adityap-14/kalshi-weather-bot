"""Regime-specialization test: is the favorite beatable in specific weather regimes?
READ-ONLY. Classify each city-day by free weather features, test favorite EV + fade EV
per regime, train/test. Real edge = +EV in BOTH halves, N>=20. Expect efficient.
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


def pull_feats(lat, lon):
    """date -> dict(tmax, wind, cloud, spread)."""
    out = {}
    try:
        r = requests.get(OM, params={"latitude": lat, "longitude": lon,
                                     "start_date": START, "end_date": END,
                                     "daily": "temperature_2m_max,windspeed_10m_max,cloudcover_mean",
                                     "temperature_unit": "fahrenheit", "timezone": "auto"},
                         timeout=40)
        d = r.json().get("daily", {}) if r.status_code < 400 else {}
        rr = requests.get(OM, params={"latitude": lat, "longitude": lon,
                                      "start_date": START, "end_date": END,
                                      "daily": "temperature_2m_max", "temperature_unit": "fahrenheit",
                                      "timezone": "auto", "models": MODELS}, timeout=40)
        dm = rr.json().get("daily", {}) if rr.status_code < 400 else {}
    except requests.RequestException:
        return {}
    t = d.get("time", [])
    prev = None
    for i, day in enumerate(t):
        spreads = [dm[k][i] for k in dm if k.startswith("temperature_2m_max") and dm[k][i] is not None]
        tmax = (d.get("temperature_2m_max") or [None] * len(t))[i]
        out[day] = {
            "wind": (d.get("windspeed_10m_max") or [None] * len(t))[i],
            "cloud": (d.get("cloudcover_mean") or [None] * len(t))[i],
            "spread": (max(spreads) - min(spreads)) if len(spreads) >= 3 else None,
            "dtemp": (tmax - prev) if (tmax is not None and prev is not None) else None,
        }
        prev = tmax
    return out


def main():
    rows = []
    for city, (lat, lon, series) in CITIES.items():
        feats = pull_feats(lat, lon); time.sleep(0.4)
        if not feats:
            continue
        for f in glob.glob(rf"C:\Reports\PurpleSalmon\kalshi_history\{series}\*.json"):
            try:
                ev = json.load(open(f, encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                continue
            date = datecode_to_date(ev.get("event", ""))
            if date not in feats:
                continue
            ms = [m for m in ev["markets"] if m.get("strike_type") == "between" and m.get("floor_strike") is not None]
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
            fa = feats[date]
            rows.append({"date": date, "won": won, "ask": ask, "bid": bid,
                         "buy_net": (100 if won else 0) - ask - bb.fee_cents(ask),
                         "fade_net": (100 if not won else 0) - (100 - bid) - bb.fee_cents(100 - bid),
                         **fa})
    report(rows)


def med(rows, key):
    vals = sorted(r[key] for r in rows if r.get(key) is not None)
    return vals[len(vals) // 2] if vals else None


def agg(rows, fld):
    n = len(rows)
    return (n, st.mean(r[fld] for r in rows)) if n else (0, 0.0)


def report(rows):
    L = ["# Regime Specialization Test (favorite buy/fade by weather regime)", ""]
    L.append(f"City-days: {len(rows)}. Per regime: buy-favorite EV and fade-favorite EV, train/test.")
    rows_d = sorted(rows, key=lambda r: r["date"]); mid = len(rows_d) // 2
    train_set = set(id(r) for r in rows_d[:mid])
    regimes = {}
    for key in ["spread", "wind", "cloud", "dtemp"]:
        m = med([r for r in rows if r.get(key) is not None], key)
        if m is None:
            continue
        regimes[f"{key}>med"] = lambda r, k=key, mm=m: r.get(k) is not None and r[k] > mm
        regimes[f"{key}<=med"] = lambda r, k=key, mm=m: r.get(k) is not None and r[k] <= mm
    L.append("")
    L.append("| Regime | side | N | TRAIN EV ¢ | TEST EV ¢ |")
    L.append("|--------|------|---|-----------|-----------|")
    flagged = []
    for name, fn in regimes.items():
        sub = [r for r in rows if fn(r)]
        tr = [r for r in sub if id(r) in train_set]; te = [r for r in sub if id(r) not in train_set]
        for side, fld in [("buy", "buy_net"), ("fade", "fade_net")]:
            ntr, etr = agg(tr, fld); nte, ete = agg(te, fld)
            L.append(f"| {name} | {side} | {len(sub)} | {etr:+.1f} | {ete:+.1f} |")
            if etr > 1 and ete > 1 and ntr >= 20 and nte >= 20:
                flagged.append(f"{name}/{side}: TRAIN {etr:+.1f}, TEST {ete:+.1f}")
    L.append("")
    if flagged:
        L.append("## POSSIBLE EDGE (+EV both halves, N>=20):")
        for x in flagged:
            L.append(f"- {x}")
    else:
        L.append("## No regime/side is +EV in BOTH train and test with N>=20 -> efficient, no edge.")
    open(r"C:\Reports\PurpleSalmon\regime-report.md", "w", encoding="utf-8").write("\n".join(L))
    print("\n".join(L).replace("¢", "c").replace("−", "-").replace("->", "->").encode("ascii", "replace").decode())
    print("\nWrote regime-report.md")


if __name__ == "__main__":
    main()
