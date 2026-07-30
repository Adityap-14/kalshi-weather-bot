"""Hunt for a NON-NWS signal: does the live METAR warming trajectory predict the
final high BEYOND the market price? READ-ONLY.

For each event, at decision time T (sweep horizons) read the station's actual temp
and recent warming rate from METAR, and the market favorite bucket at T. Test
whether (station temp vs favorite, warming rate) predicts (actual - favorite).
If the market already prices the trajectory, residual ~ 0 and there's no edge.
"""
from __future__ import annotations
import glob, json, statistics as st
from collections import defaultdict
import big_backtest as bb

CACHE = r"C:\Reports\PurpleSalmon\kalshi_history"
METAR = r"C:\Reports\PurpleSalmon\metar"


def load_metar():
    out = {}
    for f in glob.glob(METAR + r"\*.json"):
        try:
            d = json.load(open(f, encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        out[d.get("city")] = sorted(d.get("obs") or [])
    return out


def temp_at(obs, ts):
    v = None
    for t, tf in obs:
        if t <= ts:
            v = tf
        else:
            break
    return v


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


def run(H):
    metar = load_metar()
    rows = []
    for f in glob.glob(CACHE + r"\*\*.json"):
        try:
            ev = json.load(open(f, encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        ms = ev["markets"]
        ct = bb.close_ts(ms)
        obs = metar.get(ev.get("city"))
        if not ct or not obs:
            continue
        T = ct - H * 3600
        s = temp_at(obs, T)
        s3 = temp_at(obs, T - 3 * 3600)
        fav = fav_mid(ms, T)
        actual = yes_value(ms)
        if None in (s, s3, fav, actual):
            continue
        rows.append({"rate": s - s3, "s_vs_fav": s - fav,
                     "err": actual - fav})  # err>0 = high beat the market favorite
    n = len(rows)
    if n < 30:
        print(f"H={H}h: only N={n} — skip"); return
    print(f"\n=== decision {H}h pre-close — N={n} ===")
    print(f"  overall err (actual-favorite): {st.mean(r['err'] for r in rows):+.2f}F")
    # does warming RATE predict the residual?
    rs = sorted(rows, key=lambda r: r["rate"])
    k = n // 3
    for lbl, sub in [("slow-warming 3rd", rs[:k]), ("mid 3rd", rs[k:2*k]), ("fast-warming 3rd", rs[2*k:])]:
        print(f"  {lbl:<18} avg rate {st.mean(r['rate'] for r in sub):+.1f}F/3h  "
              f"-> err {st.mean(r['err'] for r in sub):+.2f}F")
    # does station-below-favorite predict the residual? (room to run)
    bs = sorted(rows, key=lambda r: r["s_vs_fav"])
    for lbl, sub in [("station far BELOW fav", bs[:k]), ("station near fav", bs[k:2*k]), ("station AT/above fav", bs[2*k:])]:
        print(f"  {lbl:<22} avg s-fav {st.mean(r['s_vs_fav'] for r in sub):+.1f}F "
              f"-> err {st.mean(r['err'] for r in sub):+.2f}F")


def main():
    print("METAR trajectory vs market — does live warming carry signal the price misses?")
    for H in (10, 8, 6, 4):
        run(H)
    print("\nRead: if 'fast-warming' or 'station below favorite' shows err clearly >+1F "
          "(and holds), the market is slow to price the trajectory = a real non-NWS edge. "
          "If err ~0 across the board, the market already prices the live obs.")


if __name__ == "__main__":
    main()
