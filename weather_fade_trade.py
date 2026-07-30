"""Convert the 'station running below favorite' residual into a real trade. READ-ONLY.

When the live station (METAR) is well below the market favorite at decision time,
the high tends to settle below the favorite. Trade: buy NO on the favorite bucket
at the real Kalshi price (100 - yes_bid). Settle: NO pays 100 if favorite != YES.
Tests whether the lag is bigger than the spread, with train/test.
"""
from __future__ import annotations
import glob, json, statistics as st
import big_backtest as bb

CACHE = r"C:\Reports\PurpleSalmon\kalshi_history"
METAR = r"C:\Reports\PurpleSalmon\metar"


def load_metar():
    out = {}
    for f in glob.glob(METAR + r"\*.json"):
        try: d = json.load(open(f, encoding="utf-8"))
        except (json.JSONDecodeError, OSError): continue
        out[d.get("city")] = sorted(d.get("obs") or [])
    return out


def temp_at(obs, ts):
    v = None
    for t, tf in obs:
        if t <= ts: v = tf
        else: break
    return v


def favorite(ms, ts):
    """Return (market_obj, yes_ask, yes_bid, mid) for highest-ask between-bucket at ts."""
    best = None
    for m in ms:
        if m.get("strike_type") != "between" or m.get("floor_strike") is None:
            continue
        a, b = bb.ask_bid_at(m.get("candles") or [], ts)
        if a is None: continue
        if best is None or a > best[1]:
            best = (m, a, b, (m["floor_strike"] + m["cap_strike"]) / 2)
    return best


def run(H, gap):
    metar = load_metar()
    rows = []
    for f in glob.glob(CACHE + r"\*\*.json"):
        try: ev = json.load(open(f, encoding="utf-8"))
        except (json.JSONDecodeError, OSError): continue
        ms = ev["markets"]; ct = bb.close_ts(ms); obs = metar.get(ev.get("city"))
        if not ct or not obs: continue
        T = ct - H * 3600
        s = temp_at(obs, T)
        fav = favorite(ms, T)
        if s is None or not fav: continue
        m, ask, bid, mid = fav
        if bid is None or not (0 < bid < 100): continue
        if (s - mid) > gap: continue            # only when station is FAR below favorite
        no_cost = 100 - bid                      # buy NO on the favorite
        no_win = (m.get("result") != "yes")      # favorite did NOT settle -> NO pays
        net = (100 - no_cost) if no_win else -no_cost
        ecode = ev["event"].split("-")[-1]
        mon = next((i for i, k in enumerate(["JAN","FEB","MAR","APR","MAY","JUN"], 1) if k in ecode), 0)
        rows.append({"mon": mon, "net": net, "no_cost": no_cost, "win": no_win})
    n = len(rows)
    if n < 20:
        print(f"  H={H}h gap<{gap}: N={n} — too few"); return
    fee = st.mean((r["net"] - (round(0.07*(100-r["no_cost"])) if r["win"] else 0)) for r in rows)
    print(f"  H={H}h, station<fav-{abs(gap)}F: N={n} | NO-win {100*sum(r['win'] for r in rows)/n:.0f}% "
          f"| avg NO cost {st.mean(r['no_cost'] for r in rows):.0f}c | gross EV {st.mean(r['net'] for r in rows):+.1f}c "
          f"| net EV {fee:+.1f}c")
    mons = sorted(set(r["mon"] for r in rows)); cut = mons[len(mons)//2]
    for lbl, sub in [("train", [r for r in rows if r["mon"] < cut]), ("test", [r for r in rows if r["mon"] >= cut])]:
        if len(sub) >= 10:
            print(f"      {lbl}: N={len(sub)} EV {st.mean(r['net'] for r in sub):+.1f}c")


def main():
    print("FADE a cold-running favorite (buy NO) at real prices:\n")
    for H in (8, 6, 4):
        for gap in (-5, -8):
            run(H, gap)
    print("\nRead: +EV net in BOTH train and test = a real live-obs edge the market lags. "
          "~0/neg = the lag is inside the spread (market already repricing).")


if __name__ == "__main__":
    main()
