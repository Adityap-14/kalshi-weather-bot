"""REAL-TIME (no-hindsight) test of the 1-min obs edge. READ-ONLY.

Walk 1-min ASOS forward. Peak-detection: when the running max hasn't increased
for W minutes (and it's afternoon), declare the peak = bucket containing the
running max, and BUY that bucket at its real 1-min Kalshi ask at that moment.
Settle for real. No future information used. Compare to buying the market
favorite at the same moment. Sweep W. If +EV at real asks => a tradeable
freshness edge; if not, the earlier 'lead' was hindsight.
"""
from __future__ import annotations
import glob, json, datetime as dt, statistics as st
import requests
import latency_test as L  # reuse pull_1min_obs, pull_1min_candles, cents, ts, station_ids

API = "https://api.elections.kalshi.com/trade-api/v2"
CACHE = r"C:\Reports\PurpleSalmon\kalshi_history"
s = requests.Session(); s.headers["Accept"] = "application/json"
CITIES = ["Phoenix", "Chicago", "Houston", "Austin", "Atlanta", "DC"]
AFTERNOON_UTC_H = 19  # ~ noon-ish local; only detect peaks after this


def bucket_for(markets, temp):
    """The between-bucket whose range contains temp."""
    for m in markets:
        if m.get("strike_type") != "between" or m.get("floor_strike") is None:
            continue
        if m["floor_strike"] - 0.5 <= temp <= m["cap_strike"] + 0.0:
            return m
    return None


def ask_at(cs, t):
    chosen = None
    for c in sorted(cs, key=lambda x: x.get("end_period_ts", 0)):
        if c.get("end_period_ts", 0) <= t:
            chosen = c
        else:
            break
    return L.cents(chosen, "yes_ask") if chosen else None


def fav_at(markets_cs, t):
    best = None
    for tk, cs in markets_cs.items():
        a = ask_at(cs, t)
        if a is None:
            continue
        if best is None or a > best[1]:
            best = (tk, a)
    return best


def main():
    sids = L.station_ids()
    results = {30: [], 45: [], 60: []}
    for f in sorted(glob.glob(CACHE + r"\*\*.json")):
        try: ev = json.load(open(f, encoding="utf-8"))
        except (json.JSONDecodeError, OSError): continue
        city = ev.get("city")
        if city not in CITIES:
            continue
        code = ev["event"].split("-")[-1]
        try:
            mon = ["JAN","FEB","MAR","APR","MAY","JUN"].index(code[2:5]) + 1
            day = f"20{code[:2]}-{mon:02d}-{int(code[5:]):02d}"
        except (ValueError, IndexError):
            continue
        if day < "2026-05-22":
            continue
        sid = sids.get(city)
        if not sid:
            continue
        obs = sorted(L.pull_1min_obs(sid, day))
        if len(obs) < 60:
            continue
        btw = [m for m in ev["markets"] if m.get("strike_type") == "between"
               and m.get("floor_strike") is not None]
        cl = max((L.ts(m["close_time"]) for m in ev["markets"] if m.get("close_time")), default=None)
        if not btw or not cl:
            continue
        for W in results:
            run_max = -999; run_max_t = None; sig_t = None
            for t, tf in obs:
                if tf > run_max:
                    run_max = tf; run_max_t = t
                # peak held for W minutes, afternoon only
                if (run_max_t is not None and (t - run_max_t) >= W * 60
                        and dt.datetime.utcfromtimestamp(t).hour >= AFTERNOON_UTC_H):
                    sig_t = t; break
            if sig_t is None:
                continue
            bkt = bucket_for(btw, run_max)
            if not bkt:
                continue
            cs = L.pull_1min_candles(ev["series"], bkt["ticker"], sig_t - 1800, sig_t + 600)
            ask = ask_at(cs, sig_t)
            if ask is None or not (0 < ask < 100):
                continue
            win = (bkt.get("result") == "yes")
            net = (100 - ask) if win else -ask
            results[W].append({"city": city, "day": day, "ask": ask, "win": win, "net": net})

    print("REAL-TIME peak-detection buy (no hindsight), at real 1-min ask:\n")
    print(f"{'W (min held)':<14}{'N':>4}{'win%':>7}{'avgAsk':>8}{'grossEV':>9}{'netEV':>8}")
    for W, rows in results.items():
        if not rows:
            print(f"{W:<14}{0:>4}  (no signals)"); continue
        n = len(rows); wr = 100 * sum(r["win"] for r in rows) / n
        ev = st.mean(r["net"] for r in rows)
        nf = st.mean((r["net"] - (round(0.07*(100-r["ask"])) if r["win"] else 0)) for r in rows)
        print(f"{W:<14}{n:>4}{wr:>6.0f}%{st.mean(r['ask'] for r in rows):>7.0f}c{ev:>+8.1f}c{nf:>+7.1f}c")
    print("\nRead: +net EV across W = a real no-hindsight freshness edge (peak detected "
          "before the market fully converged). <=0 = the market converges as fast as the obs.")


if __name__ == "__main__":
    main()
