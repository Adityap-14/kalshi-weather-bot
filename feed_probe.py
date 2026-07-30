"""Real-time sub-METAR feed probe ($0, read-only).

FINDING THAT TRIGGERED THIS: api.weather.gov (and MADIS ASOS-HFM, both free/no-auth)
serve 5-MINUTE ASOS observations in near-real-time — the IEM 1-min archive the peak
detector was validated on lags 1-2 days, but this feed could trade it live.

WHAT THIS MEASURES, per Kalshi station:
  1. availability + cadence of api.weather.gov observations (5-min vs hourly-only)
  2. latency: now - newest observation timestamp
  3. precision: integer-°C fraction (5-min obs are usually whole °C = 1.8°F steps)
  4. fidelity vs the validated source: yesterday-1 day-max from the NWS 5-min feed
     vs the IEM 1-min archive max vs each other (the number that says how much of
     the backtested peak edge survives the cadence/precision downgrade)

Report: C:\\Reports\\PurpleSalmon\\feed-probe-report.md
"""
from __future__ import annotations

import datetime as dt
import json
import statistics as st
import time

import requests

import latency_test as lt

S = requests.Session()
S.headers.update({"User-Agent": "feed-probe (research, read-only)",
                  "Accept": "application/geo+json"})
NWS = "https://api.weather.gov/stations/K{sid}/observations"
OUT = r"C:\Reports\PurpleSalmon\feed-probe-report.md"


def c_to_f(c):
    return c * 9 / 5 + 32


def latest_obs(sid, limit=12):
    try:
        r = S.get(NWS.format(sid=sid), params={"limit": limit}, timeout=30)
        if r.status_code != 200:
            return []
        out = []
        for f in r.json().get("features", []):
            p = f.get("properties", {})
            tv = (p.get("temperature") or {}).get("value")
            ts = p.get("timestamp")
            if tv is None or not ts:
                continue
            out.append((dt.datetime.fromisoformat(ts.replace("Z", "+00:00")), tv))
        return sorted(out)
    except requests.RequestException:
        return []


def day_obs(sid, day):
    """All NWS obs for a UTC day window matching the IEM pull (12Z-23:59Z)."""
    try:
        r = S.get(NWS.format(sid=sid),
                  params={"start": f"{day}T12:00:00Z", "end": f"{day}T23:59:00Z",
                          "limit": 500}, timeout=45)
        if r.status_code != 200:
            return []
        out = []
        for f in r.json().get("features", []):
            p = f.get("properties", {})
            tv = (p.get("temperature") or {}).get("value")
            if tv is not None:
                out.append(tv)
        return out
    except requests.RequestException:
        return []


def main():
    sids = lt.station_ids()
    now = dt.datetime.now(dt.timezone.utc)
    cmp_day = (now.date() - dt.timedelta(days=2)).isoformat()  # IEM-lag-safe
    rows = []
    for city, sid in sorted(sids.items()):
        obs = latest_obs(sid)
        time.sleep(0.3)
        if len(obs) < 3:
            rows.append({"city": city, "sid": sid, "ok": False})
            continue
        gaps = [(obs[i + 1][0] - obs[i][0]).total_seconds() / 60
                for i in range(len(obs) - 1)]
        cadence = st.median(gaps)
        lag = (now - obs[-1][0]).total_seconds() / 60
        n_int = sum(1 for _, v in obs if abs(v - round(v)) < 0.01)
        # fidelity: day-max NWS 5-min (deg C feed) vs IEM 1-min archive (deg F)
        nws_day = day_obs(sid, cmp_day)
        time.sleep(0.3)
        iem = lt.pull_1min_obs(sid, cmp_day)
        time.sleep(0.3)
        nws_max_f = round(c_to_f(max(nws_day)), 1) if nws_day else None
        iem_max_f = round(max(tf for _, tf in iem), 1) if iem else None
        rows.append({"city": city, "sid": sid, "ok": True,
                     "cadence_min": round(cadence, 1), "lag_min": round(lag, 1),
                     "int_c_frac": round(n_int / len(obs), 2),
                     "n_day_obs": len(nws_day),
                     "nws_max_f": nws_max_f, "iem_max_f": iem_max_f,
                     "max_diff_f": (round(nws_max_f - iem_max_f, 1)
                                    if nws_max_f is not None and iem_max_f is not None
                                    else None)})
        r = rows[-1]
        print(f"  {city:<14} {sid}: cadence {r['cadence_min']}m lag {r['lag_min']}m "
              f"dayN {r['n_day_obs']} maxdiff {r['max_diff_f']}F", flush=True)
    ok = [r for r in rows if r.get("ok")]
    sub10 = [r for r in ok if r["cadence_min"] <= 10]
    lags = [r["lag_min"] for r in ok]
    diffs = [r["max_diff_f"] for r in ok if r["max_diff_f"] is not None]
    L = ["# Real-Time Sub-METAR Feed Probe (api.weather.gov 5-min ASOS)", "",
         f"Generated {dt.datetime.now().isoformat(timespec='seconds')}  ·  "
         f"compare day {cmp_day}  ·  stations {len(rows)}", "",
         "IEM 1-min archive = validation source (lags 1-2d, settles the backtest). "
         "api.weather.gov serves the ASOS 5-min feed (same one MADIS calls ASOS-HFM) "
         "free/no-auth in near-real-time. This measures whether it can TRADE the "
         "validated peak signal: cadence, latency, whole-degC precision, and the "
         "day-max fidelity vs the 1-min archive.", ""]
    if ok:
        L += [f"- stations responding: **{len(ok)}/{len(rows)}**  ·  "
              f"sub-10-min cadence: **{len(sub10)}**",
              f"- latency: median **{st.median(lags):.0f} min** "
              f"(min {min(lags):.0f}, max {max(lags):.0f})",
              f"- day-max diff (NWS 5-min °C-rounded vs IEM 1-min °F): "
              f"median **{st.median(diffs):+.1f}°F**, |diff| ≤ 1°F on "
              f"{sum(1 for d in diffs if abs(d) <= 1)}/{len(diffs)} stations"
              if diffs else "- no day-max comparison available", ""]
    L += ["| City | Stn | Cadence min | Lag min | int-°C | day obs | NWS max°F | "
          "IEM max°F | diff |",
          "|------|-----|------------|---------|--------|---------|-----------|"
          "-----------|------|"]
    for r in rows:
        if not r.get("ok"):
            L.append(f"| {r['city']} | {r['sid']} | NO DATA | | | | | | |")
            continue
        L.append(f"| {r['city']} | {r['sid']} | {r['cadence_min']} | {r['lag_min']} | "
                 f"{r['int_c_frac']:.0%} | {r['n_day_obs']} | {r['nws_max_f']} | "
                 f"{r['iem_max_f']} | {r['max_diff_f']} |")
    L += ["", "## Read",
          "Live-tradeable needs: cadence ~5min on most stations, lag well under the "
          "45-min hold window, and day-max within ~1°F of the 1-min archive (the °C "
          "rounding costs up to 0.9°F at bucket edges — combine with hourly METAR "
          "tenths-°C T-groups to re-anchor the level). If those hold, next step is "
          "re-running the peak backtest on the DEGRADED feed (5-min/whole-°C) to "
          "re-measure EV before any live decision. Synoptic (free token) is the "
          "upgrade path if NWS lag is marginal."]
    open(OUT, "w", encoding="utf-8").write("\n".join(L) + "\n")
    print(f"\n[feed-probe] wrote {OUT}")


if __name__ == "__main__":
    main()
