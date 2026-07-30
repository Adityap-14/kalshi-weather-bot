"""Weather-trend hunt: does the actual high systematically beat/miss the MARKET's
morning-implied high, by city/station and by season? READ-ONLY, big sample.

A7-style: a physical/station bias the market under-prices is tradeable only if
(actual - market_favorite) is consistently non-zero AND bigger than the spread,
in BOTH train and test. Uses the full kalshi_history cache (no AFD needed).
"""
from __future__ import annotations
import glob, json, statistics as st
from collections import defaultdict
import big_backtest as bb

CACHE = r"C:\Reports\PurpleSalmon\kalshi_history"
H = 8  # market-implied measured ~8h pre-close (his ~morning entry window)
MONTHS = {"JAN":1,"FEB":2,"MAR":3,"APR":4,"MAY":5,"JUN":6}


def yes_value(ms):
    y = next((m for m in ms if m.get("result") == "yes"), None)
    if not y:
        return None
    t, f, c = y.get("strike_type"), y.get("floor_strike"), y.get("cap_strike")
    if t == "between" and f is not None and c is not None:
        return (f + c) / 2
    if t == "less" and c is not None:
        return c - 0.5
    if t == "greater" and f is not None:
        return f + 0.5
    return None


def fav_mid(ms, ts):
    """Market favorite bucket midpoint at ts (highest yes_ask between-market)."""
    best = None
    for m in ms:
        if m.get("strike_type") != "between" or m.get("floor_strike") is None:
            continue
        a, _ = bb.ask_bid_at(m.get("candles") or [], ts)
        if a is None:
            continue
        if best is None or a > best[0]:
            best = (a, (m["floor_strike"] + m["cap_strike"]) / 2)
    return best[1] if best else None


def main():
    rows = []
    for f in glob.glob(CACHE + r"\*\*.json"):
        try:
            ev = json.load(open(f, encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        ms = ev["markets"]
        ct = bb.close_ts(ms)
        if not ct:
            continue
        actual = yes_value(ms)
        fav = fav_mid(ms, ct - H * 3600)
        if actual is None or fav is None:
            continue
        ecode = ev["event"].split("-")[-1]
        mon = next((MONTHS[k] for k in MONTHS if k in ecode), 0)
        rows.append({"city": ev.get("city"), "month": mon,
                     "err": actual - fav})  # + = high beat the market (came in hotter)
    n = len(rows)
    print(f"City-days: {n}  (err = actual high - market favorite, °F; + = market too cool)\n")
    print(f"OVERALL mean err: {st.mean(r['err'] for r in rows):+.2f}F  "
          f"median {st.median(r['err'] for r in rows):+.1f}  "
          f"%above {100*sum(1 for r in rows if r['err']>0)/n:.0f}  "
          f"%below {100*sum(1 for r in rows if r['err']<0)/n:.0f}")

    # split train/test by month (earlier vs later)
    mons = sorted(set(r["month"] for r in rows))
    cut = mons[len(mons)//2]
    def stats(sub):
        if len(sub) < 8: return None
        return len(sub), st.mean(r["err"] for r in sub)

    print("\nBY CITY (mean err, train=early months / test=late):")
    print(f"  {'city':<14}{'N':>4}{'allErr':>8}{'trainErr':>9}{'testErr':>8}  robust?")
    g = defaultdict(list)
    for r in rows: g[r["city"]].append(r)
    for c in sorted(g, key=lambda x: -abs(st.mean(r['err'] for r in g[x]))):
        s = g[c]
        if len(s) < 12: continue
        tr = [r for r in s if r["month"] < cut]; te = [r for r in s if r["month"] >= cut]
        at = st.mean(r['err'] for r in s)
        trv = st.mean(r['err'] for r in tr) if len(tr)>=5 else float('nan')
        tev = st.mean(r['err'] for r in te) if len(te)>=5 else float('nan')
        robust = "YES" if (trv==trv and tev==tev and trv*tev>0 and abs(trv)>1 and abs(tev)>1) else ""
        print(f"  {c:<14}{len(s):>4}{at:>+8.2f}{trv:>+9.2f}{tev:>+8.2f}  {robust}")

    print("\nBY MONTH (seasonal warming bias?):")
    gm = defaultdict(list)
    for r in rows: gm[r["month"]].append(r)
    for m in sorted(gm):
        s = gm[m]
        print(f"  month {m}: N={len(s):>4}  mean err {st.mean(r['err'] for r in s):+.2f}F")
    print("\nRead: a tradeable station trend needs |err|>~1F (half a bucket) with the "
          "SAME sign in train AND test. The bid-ask spread (~3-5c) sets the bar to clear.")


if __name__ == "__main__":
    main()
