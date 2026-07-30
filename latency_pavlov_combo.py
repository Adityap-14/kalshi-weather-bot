"""COMBINE: 1-min obs peak-detection ON Pavlov's selected city-days. READ-ONLY.

Hypothesis: Pavlov pre-filters to clean-pattern cities (stable heating) where the
real-time peak signal is more reliable, and his box gives a spatial prior to
reject false-peak buckets. Test the no-hindsight peak-buy on his APPROVED picks:
  A) buy the obs-peak bucket on every Pavlov-approved city-day
  B) buy ONLY when the obs-peak bucket lands inside his published box (combo gate)
vs the all-cities baseline (win 59% / +3.7c / 1.0 sigma).
"""
from __future__ import annotations
import glob, json, datetime as dt, statistics as st, math
import latency_test as L
import big_maxwell_backtest as bm

REPORTS = r"C:\Reports\PurpleSalmon"
CACHE = r"C:\Reports\PurpleSalmon\kalshi_history"
W = 45
AFT = 19


def bucket_for(ms, temp):
    for m in ms:
        if (m.get("strike_type") == "between" and m.get("floor_strike") is not None
                and m["floor_strike"] - 0.5 <= temp <= m["cap_strike"]):
            return m
    return None


def ask_at(cs, t):
    ch = None
    for c in sorted(cs, key=lambda x: x.get("end_period_ts", 0)):
        if c.get("end_period_ts", 0) <= t:
            ch = c
        else:
            break
    return L.cents(ch, "yes_ask") if ch else None


def main():
    sids = L.station_ids()
    A, B = [], []
    for folder in sorted(glob.glob(f"{REPORTS}\\2026-05-*")):
        day = folder.split("\\")[-1]
        code = bm.datecode(day)
        p_ = f"{folder}\\pdf-extraction-cache.json"
        if not code:
            continue
        try:
            ext = json.load(open(p_, encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            continue
        for p in (ext.get("extraction") or {}).get("analyzed_positions") or []:
            if p.get("pdf_status") != "APPROVED":
                continue
            city = p.get("city")
            series = bm.CITY_SERIES.get(city)
            sid = sids.get(city)
            bf, bc = p.get("box_floor_f"), p.get("box_ceiling_f")
            if not series or not sid or None in (bf, bc):
                continue
            ev = bm.load_event(series, code)
            if not ev:
                continue
            btw = [m for m in ev["markets"] if m.get("strike_type") == "between"
                   and m.get("floor_strike") is not None]
            cl = max((L.ts(m["close_time"]) for m in ev["markets"] if m.get("close_time")), default=None)
            if not btw or not cl:
                continue
            obs = sorted(L.pull_1min_obs(sid, day))
            if len(obs) < 60:
                continue
            rm = -999; rmt = None; sig = None
            for t, tf in obs:
                if tf > rm:
                    rm = tf; rmt = t
                if rmt and (t - rmt) >= W * 60 and dt.datetime.utcfromtimestamp(t).hour >= AFT:
                    sig = t; break
            if not sig:
                continue
            bkt = bucket_for(btw, rm)
            if not bkt:
                continue
            cs = L.pull_1min_candles(ev["series"], bkt["ticker"], sig - 1800, sig + 600)
            ask = ask_at(cs, sig)
            if ask is None or not (0 < ask < 100):
                continue
            win = (bkt.get("result") == "yes")
            row = {"city": city, "day": day, "ask": ask, "win": win,
                   "net": (100 - ask) if win else -ask,
                   "in_box": bf <= rm <= bc}
            A.append(row)
            if row["in_box"]:
                B.append(row)

    def rep(rows, label):
        n = len(rows)
        if not n:
            print(f"{label}: (none)"); return
        wr = sum(r["win"] for r in rows) / n
        ak = st.mean(r["ask"] for r in rows)
        ev = st.mean(r["net"] for r in rows)
        nf = st.mean((r["net"] - (round(0.07*(100-r["ask"])) if r["win"] else 0)) for r in rows)
        se = math.sqrt(wr*(1-wr)/n)*100
        sig = (100*wr - ak)/se if se else 0
        print(f"{label}: N={n} | win {100*wr:.0f}% vs ask {ak:.0f}c | gross {ev:+.1f}c "
              f"net {nf:+.1f}c | {sig:.1f} sigma")

    print("PAVLOV x LATENCY COMBO (May, no hindsight, real 1-min ask):\n")
    print("baseline (all 20 cities, no Pavlov filter): N=186 win 59% +3.7c 1.0 sigma\n")
    rep(A, "A) peak-buy on Pavlov APPROVED city-days")
    rep(B, "B) + only when obs-peak bucket is INSIDE his box")
    # how often the in-box gate fired
    if A:
        print(f"\nobs-peak landed inside his box {len(B)}/{len(A)} = {100*len(B)/len(A):.0f}% of the time")
    print("\nRead: if A or especially B shows higher win-vs-ask and >2 sigma, the combo "
          "(his selection + obs timing) is a real edge worth a live forward test.")


if __name__ == "__main__":
    main()
