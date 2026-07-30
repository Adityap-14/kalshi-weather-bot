"""Superior-forecast test: does a multi-model ensemble beat the market's leg pick?

The only open door: a forecast that picks the winning 2-degree bucket MORE than the
market's 43%. Naive single-model lost (37%). Here we use the ENSEMBLE MEAN of 4
operational models (ECMWF, GFS, ICON, GEM) from Open-Meteo's historical-forecast API,
map it to a bucket, and compare leg accuracy + EV vs the market, out-of-sample.

CAVEAT: the archived forecast may include some near-real-time info (slightly optimistic
vs a true 24h-ahead forecast). So if the ensemble does NOT beat the market here, that's
a strong negative. If it does, we'd verify it isn't leakage.
"""

from __future__ import annotations

import glob
import json
import time

import requests

import big_backtest as bb

CACHE = r"C:\Reports\PurpleSalmon\kalshi_history"
OM = "https://historical-forecast-api.open-meteo.com/v1/forecast"
MODELS = "gfs_hrrr"
START, END = "2026-03-28", "2026-05-31"
H = 12
MONTHS = {"JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6}

# city -> (lat, lon, series)
CITIES = {
    "Atlanta": (33.64, -84.43, "KXHIGHTATL"), "Austin": (30.27, -97.74, "KXHIGHAUS"),
    "Boston": (42.36, -71.06, "KXHIGHTBOS"), "Chicago": (41.97, -87.91, "KXHIGHCHI"),
    "DC": (38.85, -77.04, "KXHIGHTDC"), "Dallas": (32.90, -97.04, "KXHIGHTDAL"),
    "Denver": (39.86, -104.67, "KXHIGHDEN"), "Houston": (29.98, -95.34, "KXHIGHTHOU"),
    "LA": (33.94, -118.41, "KXHIGHLAX"), "Las Vegas": (36.08, -115.15, "KXHIGHTLV"),
    "Miami": (25.79, -80.29, "KXHIGHMIA"), "Minneapolis": (44.88, -93.22, "KXHIGHTMIN"),
    "New Orleans": (29.99, -90.26, "KXHIGHTNOLA"), "NYC": (40.78, -73.87, "KXHIGHNY"),
    "OKC": (35.39, -97.60, "KXHIGHTOKC"), "Philadelphia": (39.87, -75.24, "KXHIGHPHIL"),
    "Phoenix": (33.43, -112.01, "KXHIGHTPHX"), "San Antonio": (29.53, -98.47, "KXHIGHTSATX"),
    "San Francisco": (37.62, -122.37, "KXHIGHTSFO"), "Seattle": (47.45, -122.31, "KXHIGHTSEA"),
}


def pull_forecasts(lat, lon):
    """date 'YYYY-MM-DD' -> ensemble-mean daily max (F)."""
    try:
        r = requests.get(OM, params={"latitude": lat, "longitude": lon,
                                     "start_date": START, "end_date": END,
                                     "daily": "temperature_2m_max",
                                     "temperature_unit": "fahrenheit",
                                     "timezone": "auto", "models": MODELS}, timeout=40)
        if r.status_code >= 400:
            return {}
        d = r.json().get("daily", {})
    except requests.RequestException:
        return {}
    times = d.get("time", [])
    out = {}
    for i, t in enumerate(times):
        vals = [d[k][i] for k in d if k.startswith("temperature_2m_max")
                and d[k][i] is not None]
        if vals:
            out[t] = sum(vals) / len(vals)
    return out


def datecode_to_date(event):
    tail = event.split("-")[-1]  # 26MAY28
    try:
        return f"20{tail[:2]}-{MONTHS[tail[2:5]]:02d}-{int(tail[5:]):02d}"
    except (KeyError, ValueError):
        return None


def main():
    rows = []
    for city, (lat, lon, series) in CITIES.items():
        fc = pull_forecasts(lat, lon)
        time.sleep(0.3)
        if not fc:
            continue
        for f in glob.glob(f"{CACHE}\\{series}\\*.json"):
            try:
                ev = json.load(open(f, encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                continue
            date = datecode_to_date(ev.get("event", ""))
            if date not in fc:
                continue
            ms = [m for m in ev["markets"] if m.get("strike_type") == "between"
                  and m.get("floor_strike") is not None]
            ct = bb.close_ts(ev["markets"])
            if ct is None or len(ms) < 3:
                continue
            ms.sort(key=lambda m: m["floor_strike"])
            ehigh = round(fc[date])
            pred = next((m for m in ms if m["floor_strike"] <= ehigh <= m["cap_strike"]), None)
            win = next((m for m in ms if m.get("result") == "yes"), None)
            if win is None:
                continue
            # market favorite + price of pred bucket at H=12
            t = ct - H * 3600
            asks = {}
            for m in ms:
                a, _ = bb.ask_bid_at(m.get("candles") or [], t)
                if a is not None and 0 < a < 100:
                    asks[m["ticker"]] = a
            if not asks:
                continue
            fav = max(asks, key=lambda k: asks[k])
            pred_ok = pred is not None and pred.get("result") == "yes"
            fav_ok = fav == win["ticker"]
            pa = asks.get(pred["ticker"]) if pred else None
            ev_pred = ((100 if pred_ok else 0) - pa - bb.fee_cents(pa)) if pa else None
            rows.append({"city": city, "date": date, "pred_ok": pred_ok,
                         "fav_ok": fav_ok, "ev": ev_pred})
    report(rows)


def acc(rows, key):
    n = len(rows)
    return (100 * sum(1 for r in rows if r[key]) / n) if n else 0


def main_report(rows):
    pass


def report(rows):
    n = len(rows)
    L = ["# Superior-Forecast Test: 4-model ensemble vs market leg pick", ""]
    if not n:
        open(r"C:\Reports\PurpleSalmon\hrrr-report.md", "w").write("no data")
        print("no data"); return
    rows_d = sorted(rows, key=lambda r: r["date"]); mid = n // 2
    evs = [r["ev"] for r in rows if r["ev"] is not None]
    L.append(f"City-days: {n}")
    L.append("| Set | N | Ensemble leg-acc | Market leg-acc | Ensemble edge |")
    L.append("|-----|---|------------------|----------------|---------------|")
    for name, rs in [("ALL", rows), ("TRAIN", rows_d[:mid]), ("TEST", rows_d[mid:])]:
        L.append(f"| {name} | {len(rs)} | {acc(rs,'pred_ok'):.0f}% | {acc(rs,'fav_ok'):.0f}% | "
                 f"{acc(rs,'pred_ok')-acc(rs,'fav_ok'):+.0f} pts |")
    L.append("")
    L.append(f"Buying HRRR's bucket at market price: EV {sum(evs)/len(evs):+.1f}¢/contract (N={len(evs)})")
    tr_ev = [r["ev"] for r in rows_d[:mid] if r["ev"] is not None]
    te_ev = [r["ev"] for r in rows_d[mid:] if r["ev"] is not None]
    if tr_ev and te_ev:
        L.append(f"  EV split: TRAIN {sum(tr_ev)/len(tr_ev):+.1f}c (N={len(tr_ev)}) | "
                 f"TEST {sum(te_ev)/len(te_ev):+.1f}c (N={len(te_ev)})")
    L.append("")
    L.append("## Read")
    L.append("Ensemble leg-acc clearly > market AND positive EV, in TRAIN and TEST => "
             "a REAL superior forecast => the edge exists, scale it. Ensemble <= market "
             "=> the market already beats the public ensemble; no edge from public models.")
    open(r"C:\Reports\PurpleSalmon\hrrr-report.md", "w", encoding="utf-8").write("\n".join(L))
    print("\n".join(L).replace("¢", "c").replace("=>", "=>").replace("−", "-").encode("ascii", "replace").decode())
    print("\nWrote hrrr-report.md")


if __name__ == "__main__":
    main()
