"""PROOF OF CONCEPT — does 1-min ASOS lead the Kalshi price? READ-ONLY.

For recent settled city-days, take the EVENTUAL WINNING bucket. Pull 1-min station
temps (Iowa Mesonet) + 1-min Kalshi candles for that bucket. Measure:
  - obs_signal_time: first minute the station enters the winning bucket's range
    (a real-time observer would 'know' this bucket is live then),
  - price_conv_time: first minute the bucket's yes_ask crosses 60c (market conviction),
  - lead = price_conv - obs_signal (positive = obs leads price = exploitable window),
  - ask at obs_signal time (what you could have paid before convergence).
"""
from __future__ import annotations
import glob, json, datetime as dt
import requests
import statistics as st

API = "https://api.elections.kalshi.com/trade-api/v2"
ASOS = "https://mesonet.agron.iastate.edu/cgi-bin/request/asos1min.py"
CACHE = r"C:\Reports\PurpleSalmon\kalshi_history"
METAR = r"C:\Reports\PurpleSalmon\metar"
s = requests.Session(); s.headers["Accept"] = "application/json"

# liquid cities to sample
CITIES = ["Phoenix", "Chicago", "Houston", "Austin", "Atlanta", "DC"]


def station_ids():
    out = {}
    for f in glob.glob(METAR + r"\*.json"):
        try: d = json.load(open(f, encoding="utf-8"))
        except (json.JSONDecodeError, OSError): continue
        out[d.get("city")] = d.get("station")
    return out


def ts(x):
    return int(dt.datetime.fromisoformat(x.replace("Z", "+00:00")).timestamp())


def pull_1min_obs(sid, day):
    """day 'YYYY-MM-DD' -> list of (unix_ts, tempF)."""
    try:
        r = s.get(ASOS, params={"station": sid, "vars": "tmpf",
                                "sts": f"{day}T12:00Z", "ets": f"{day}T23:59Z",
                                "sample": "1min", "what": "download", "tz": "UTC",
                                "delim": "comma"}, timeout=45)
        out = []
        for ln in r.text.strip().split("\n")[1:]:
            p = ln.split(",")
            if len(p) >= 4 and p[3].strip():
                try:
                    t = int(dt.datetime.strptime(p[2].strip(), "%Y-%m-%d %H:%M")
                            .replace(tzinfo=dt.timezone.utc).timestamp())
                    out.append((t, float(p[3])))
                except ValueError:
                    pass
        return out
    except requests.RequestException:
        return []


def pull_1min_candles(series, ticker, st_ts, et_ts):
    try:
        r = s.get(f"{API}/series/{series}/markets/{ticker}/candlesticks",
                  params={"start_ts": st_ts, "end_ts": et_ts, "period_interval": 1}, timeout=30)
        return r.json().get("candlesticks", []) if r.status_code == 200 else []
    except requests.RequestException:
        return []


def cents(c, side):
    v = (c.get(side) or {})
    if not isinstance(v, dict):
        return None
    cd = v.get("close_dollars")
    if cd is not None:
        try:
            return round(float(cd) * 100)
        except (TypeError, ValueError):
            return None
    return v.get("close")


def main():
    sids = station_ids()
    rows = []
    for f in sorted(glob.glob(CACHE + r"\*\*.json")):
        try: ev = json.load(open(f, encoding="utf-8"))
        except (json.JSONDecodeError, OSError): continue
        city = ev.get("city")
        if city not in CITIES:
            continue
        code = ev["event"].split("-")[-1]  # 26MAY28
        try:
            mon = ["JAN","FEB","MAR","APR","MAY","JUN"].index(code[2:5]) + 1
            day = f"20{code[:2]}-{mon:02d}-{int(code[5:]):02d}"
        except (ValueError, IndexError):
            continue
        if day < "2026-05-22":           # recent sample only
            continue
        win = next((m for m in ev["markets"] if m.get("result") == "yes"
                    and m.get("strike_type") == "between"
                    and m.get("floor_strike") is not None), None)
        if not win:
            continue
        sid = sids.get(city)
        if not sid:
            continue
        obs = pull_1min_obs(sid, day)
        if not obs:
            continue
        lo, hi = win["floor_strike"], win["cap_strike"]
        # obs signal: first minute station temp is within [lo-0.5, hi] (entering the bucket)
        sig = next((t for t, tf in obs if lo - 0.5 <= tf <= hi), None)
        if sig is None:
            continue
        series = ev["series"]
        # candles around the obs signal window through close
        cl = max((ts(m["close_time"]) for m in ev["markets"] if m.get("close_time")), default=None)
        if not cl:
            continue
        cs = pull_1min_candles(series, win["ticker"], sig - 3600, cl)
        # price at obs signal: last ask <= sig ; price conv: first ask>=60 after sig
        ask_at_sig = None; conv = None
        for c in sorted(cs, key=lambda x: x.get("end_period_ts", 0)):
            t = c.get("end_period_ts"); a = cents(c, "yes_ask")
            if a is None: continue
            if t <= sig:
                ask_at_sig = a
            if t >= sig and conv is None and a >= 60:
                conv = t
        lead = (conv - sig) / 60 if conv else None
        rows.append({"city": city, "day": day, "win": f"{lo}-{hi}",
                     "ask_at_sig": ask_at_sig, "lead_min": lead,
                     "n_candles": len(cs)})
        print(f"  {day} {city:<9} win {lo}-{hi} | obs-signal ask={ask_at_sig} | "
              f"price>=60c lead {('%.0f min' % lead) if lead is not None else 'n/a'} | candles {len(cs)}")

    print(f"\nSample: {len(rows)} city-days")
    leads = [r["lead_min"] for r in rows if r["lead_min"] is not None]
    asks = [r["ask_at_sig"] for r in rows if r["ask_at_sig"] is not None]
    if leads:
        print(f"Obs LEADS price>=60c by median {st.median(leads):.0f} min (mean {st.mean(leads):.0f}); "
              f"{sum(1 for l in leads if l>0)}/{len(leads)} positive lead")
    if asks:
        print(f"Ask available at obs-signal moment: median {st.median(asks):.0f}c "
              f"(if <<100, that's the entry before convergence)")
    print("\nRead: large positive lead AND low ask-at-signal = a real freshness window "
          "you could trade. ~0 lead or high ask = market already moved with the obs.")


if __name__ == "__main__":
    main()
