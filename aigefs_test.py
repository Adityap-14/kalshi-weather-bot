"""AIGEFS / AI-forecast test: does NOAA's AI weather model (GraphCast architecture)
beat the Kalshi price? The one public forecasting input our exhaustive search never
tested directly (predictandprofit.io's HGEFS edge claim). READ-ONLY, OOS.

Pivot note: Open-Meteo's ENSEMBLE API (31-member member-count, their exact method) was
quota-throttled after heavy testing, but the FORECAST API serves all models. So we pull
five DETERMINISTIC models in one call per city and test the same questions:
  - AI models: gfs_graphcast025 (GraphCast = AIGEFS architecture), ecmwf_aifs025 (ECMWF AIFS)
  - Physics baselines: gfs_seamless, ecmwf_ifs025, icon_seamless
Each model -> a 2F bucket pick. "Model-consensus probability" = fraction of the 5 models
landing in a bucket (coarse proxy for ensemble member-count). Their trade rule (buy when
prob - ask >= EDGE) and their agreement filter (AI agrees with physics) are tested vs the
market favorite, OOS with TRAIN/TEST split.

CAVEAT (same as superior_forecast): archived forecasts may carry slight near-real-time
optimism, so a NEGATIVE result is a strong negative.

Output: C:\\Reports\\PurpleSalmon\\aigefs-report.md
"""
from __future__ import annotations
import glob, json, time, statistics as st
import requests
import big_backtest as bb
from superior_forecast import CITIES, datecode_to_date

CACHE = r"C:\Reports\PurpleSalmon\kalshi_history"
HFC = "https://historical-forecast-api.open-meteo.com/v1/forecast"
AI_MODELS = ["gfs_graphcast025", "ecmwf_aifs025"]
PHYS_MODELS = ["gfs_seamless", "ecmwf_ifs025", "icon_seamless"]
MODELS = AI_MODELS + PHYS_MODELS
START, END = "2026-03-28", "2026-05-31"
H = 12
EDGE_THRESH = 10
OUT = r"C:\Reports\PurpleSalmon\aigefs-report.md"


def pull_models(lat, lon, tries=5):
    """date -> {model: daily_max_F} for all MODELS, one request."""
    params = {"latitude": lat, "longitude": lon, "start_date": START, "end_date": END,
              "daily": "temperature_2m_max", "temperature_unit": "fahrenheit",
              "timezone": "auto", "models": ",".join(MODELS)}
    d = {}
    for i in range(tries):
        try:
            r = requests.get(HFC, params=params, timeout=60)
        except requests.RequestException:
            time.sleep(2.0 * (i + 1)); continue
        if r.status_code == 429 or r.status_code >= 500:
            time.sleep(3.0 * (i + 1)); continue
        if r.status_code >= 400:
            return {}
        d = r.json().get("daily", {}); break
    times = d.get("time", [])
    out = {}
    for i, t in enumerate(times):
        row = {}
        for m in MODELS:
            k = f"temperature_2m_max_{m}"
            if k in d and i < len(d[k]) and d[k][i] is not None:
                row[m] = d[k][i]
        if row:
            out[t] = row
    return out


def bucket_of(buckets, val):
    if val is None:
        return None
    h = round(val)
    return next((m for m in buckets if m["floor_strike"] <= h <= m["cap_strike"]), None)


def main():
    rows, trades = [], []
    for city, (lat, lon, series) in CITIES.items():
        fc = pull_models(lat, lon); time.sleep(1.5)
        if not fc:
            print(f"  [warn] {city}: no forecast data (skipped)", flush=True)
            continue
        print(f"  [{city}] dates={len(fc)}", flush=True)
        for f in glob.glob(f"{CACHE}\\{series}\\*.json"):
            try:
                ev = json.load(open(f, encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                continue
            date = datecode_to_date(ev.get("event", ""))
            if date not in fc:
                continue
            buckets = [m for m in ev["markets"] if m.get("strike_type") == "between"
                       and m.get("floor_strike") is not None]
            ct = bb.close_ts(ev["markets"])
            win = next((m for m in buckets if m.get("result") == "yes"), None)
            if ct is None or len(buckets) < 3 or win is None:
                continue
            buckets.sort(key=lambda m: m["floor_strike"])
            vals = fc[date]

            t = ct - H * 3600
            asks = {}
            for m in buckets:
                a, _ = bb.ask_bid_at(m.get("candles") or [], t)
                if a is not None and 0 < a < 100:
                    asks[m["ticker"]] = a
            if not asks:
                continue
            fav = max(asks, key=lambda k: asks[k])
            fav_ok = (fav == win["ticker"])

            # each model -> bucket pick
            picks = {m: bucket_of(buckets, vals.get(m)) for m in MODELS}
            # model-consensus count per bucket (across the models that produced a pick)
            present = [m for m in MODELS if picks[m] is not None]
            cnt = {b["ticker"]: sum(1 for m in present if picks[m]["ticker"] == b["ticker"])
                   for b in buckets}
            nmod = len(present) or 1
            cons_pick = max(buckets, key=lambda b: cnt[b["ticker"]])  # consensus mode bucket
            gc_pick = picks["gfs_graphcast025"]
            aifs_pick = picks["ecmwf_aifs025"]
            # AI vs physics agreement: AI consensus bucket == physics consensus bucket
            def mode(ms):
                pk = [picks[m]["ticker"] for m in ms if picks[m]]
                return max(set(pk), key=pk.count) if pk else None
            ai_mode, phys_mode = mode(AI_MODELS), mode(PHYS_MODELS)
            agree = ai_mode is not None and ai_mode == phys_mode

            def ev_of(pick):
                if not pick or pick["ticker"] not in asks:
                    return None
                pa = asks[pick["ticker"]]
                return (100 if pick.get("result") == "yes" else 0) - pa - bb.fee_cents(pa)

            rows.append({"date": date, "city": city, "fav_ok": fav_ok,
                         "cons_ok": cons_pick.get("result") == "yes",
                         "gc_ok": (gc_pick.get("result") == "yes") if gc_pick else None,
                         "aifs_ok": (aifs_pick.get("result") == "yes") if aifs_pick else None,
                         "agree": agree,
                         "ev_cons": ev_of(cons_pick), "ev_gc": ev_of(gc_pick),
                         "ev_fav": ev_of(next((m for m in buckets if m["ticker"] == fav), None))})

            # their trade rule: buy buckets where consensus prob - ask >= EDGE_THRESH
            for b in buckets:
                tk = b["ticker"]
                if tk not in asks:
                    continue
                prob = 100.0 * cnt[tk] / nmod
                if prob - asks[tk] >= EDGE_THRESH:
                    pa = asks[tk]
                    trades.append({"date": date, "agree": (ai_mode == tk),
                                   "ev": (100 if b.get("result") == "yes" else 0) - pa - bb.fee_cents(pa)})
    report(rows, trades)


def acc(rows, key):
    rs = [r for r in rows if r.get(key) is not None]
    return (100 * sum(1 for r in rs if r[key]) / len(rs)) if rs else 0.0


def evavg(rows, key):
    vs = [r[key] for r in rows if r.get(key) is not None]
    return (sum(vs) / len(vs)) if vs else 0.0


def report(rows, trades):
    n = len(rows)
    L = ["# AIGEFS / AI-Forecast Test vs the Kalshi Price", ""]
    if not n:
        open(OUT, "w", encoding="utf-8").write("no data\n"); print("no data"); return
    rows.sort(key=lambda r: r["date"]); mid = n // 2
    sets = [("ALL", rows), ("TRAIN", rows[:mid]), ("TEST", rows[mid:])]
    L += [f"City-days: {n}  ·  models: {', '.join(MODELS)}  ·  H={H}h  ·  edge>= {EDGE_THRESH}pts", "",
          "## Bucket-pick leg accuracy (higher = better forecaster than the price)",
          "| Set | N | Market fav | 5-model consensus | GraphCast(AI) | AIFS(AI) |",
          "|-----|---|-----------|-------------------|---------------|----------|"]
    for name, rs in sets:
        L.append(f"| {name} | {len(rs)} | {acc(rs,'fav_ok'):.0f}% | {acc(rs,'cons_ok'):.0f}% | "
                 f"{acc(rs,'gc_ok'):.0f}% | {acc(rs,'aifs_ok'):.0f}% |")
    L += ["", "## EV of buying a model's bucket at market ask (¢/contract)",
          "| Set | Market fav | Consensus | GraphCast |",
          "|-----|-----------|-----------|-----------|"]
    for name, rs in sets:
        L.append(f"| {name} | {evavg(rs,'ev_fav'):+.1f} | {evavg(rs,'ev_cons'):+.1f} | {evavg(rs,'ev_gc'):+.1f} |")
    agr = [r for r in rows if r["agree"]]
    dis = [r for r in rows if not r["agree"]]
    L += ["", "## AI<->physics agreement filter (their divergence-rejection edge)",
          f"- AGREE (n={len(agr)}): consensus leg-acc {acc(agr,'cons_ok'):.0f}% vs market "
          f"{acc(agr,'fav_ok'):.0f}%; EV {evavg(agr,'ev_cons'):+.1f}c",
          f"- DISAGREE (n={len(dis)}): consensus leg-acc {acc(dis,'cons_ok'):.0f}% vs market "
          f"{acc(dis,'fav_ok'):.0f}%; EV {evavg(dis,'ev_cons'):+.1f}c"]
    L += ["", f"## Their trade rule: buy buckets where consensus prob - ask >= {EDGE_THRESH}pts"]
    if trades:
        trades.sort(key=lambda x: x["date"]); tm = len(trades) // 2
        for name, ts in [("ALL", trades), ("TRAIN", trades[:tm]), ("TEST", trades[tm:]),
                         ("AGREE-only", [t for t in trades if t["agree"]])]:
            if ts:
                ev = st.mean(t["ev"] for t in ts)
                wr = 100 * sum(1 for t in ts if t["ev"] > 0) / len(ts)
                L.append(f"- {name}: n={len(ts)}  win {wr:.0f}%  EV {ev:+.1f}c  tot ${sum(t['ev'] for t in ts)/100:+.2f}")
    else:
        L.append("- (no buckets cleared the edge threshold)")
    L += ["", "## Read",
          "AI (GraphCast/AIFS) or consensus clearly beats market leg-acc AND the trade rule is "
          "+EV in TEST AND agreement helps => a real public-model edge (the first). Otherwise the "
          "AI forecast is priced in like every other public model (NWS/GFS/HRRR/ECMWF/METAR) — "
          "closes the last forecasting-input door. NOTE: 31-member AIGEFS ensemble member-count "
          "(their exact method) pending Open-Meteo ensemble-API quota reset; this is the "
          "deterministic AI-model version."]
    open(OUT, "w", encoding="utf-8").write("\n".join(L) + "\n")
    print("\n".join(L).encode("ascii", "replace").decode())
    print(f"\nWrote {OUT}")


if __name__ == "__main__":
    main()
