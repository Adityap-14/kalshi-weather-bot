"""Test Maxwell's A7 signal properly. READ-ONLY.

Claim: when Open-Meteo is 2-3F+ below his box floor, the high lands BELOW the box.
Two measurements:
  (1) DIRECTION: among A7-firing picks, what fraction actually settled UNDER the box?
  (2) TRADE: buy the bucket just below the box floor (cap_strike == box_floor-1) at
      the real Kalshi ask, settle for real. Compare to control (OM not below floor).
"""
from __future__ import annotations
import glob, os, json, statistics as st
import big_backtest as bb, big_maxwell_backtest as bm

REPORTS = r"C:\Reports\PurpleSalmon"
H = 8


def yes_value(ms):
    """Representative high from the settled YES bucket (edge buckets use present strike)."""
    y = next((m for m in ms if m.get("result") == "yes"), None)
    if not y:
        return None
    f, c = y.get("floor_strike"), y.get("cap_strike")
    if f is not None and c is not None:
        return (f + c) / 2
    return c if c is not None else f


def just_below_bucket(ms, box_floor):
    """The 2F between-bucket directly under the box (cap_strike == box_floor-1)."""
    for m in ms:
        if m.get("strike_type") == "between" and m.get("cap_strike") == box_floor - 1:
            return m
    return None


def main():
    a7, ctrl = [], []
    for folder in sorted(glob.glob(os.path.join(REPORTS, "2026-*"))):
        code = bm.datecode(os.path.basename(folder))
        if not code:
            continue
        p_ = os.path.join(folder, "pdf-extraction-cache.json")
        if not os.path.exists(p_):
            continue
        try:
            ext = json.load(open(p_, encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        for p in (ext.get("extraction") or {}).get("analyzed_positions") or []:
            if p.get("pdf_status") != "APPROVED":
                continue
            series = bm.CITY_SERIES.get(p.get("city"))
            bf, bc = p.get("box_floor_f"), p.get("box_ceiling_f")
            om = p.get("live_om_f") or p.get("pdf_om_f")
            if not series or bf is None or bc is None or om is None:
                continue
            ev = bm.load_event(series, code)
            if not ev:
                continue
            ms = ev["markets"]
            hv = yes_value(ms)
            if hv is None:
                continue
            direction = "under" if hv < bf else ("over" if hv > bc else "hit")
            # the just-below bucket trade
            jb = just_below_bucket(ms, bf)
            ask = res = None
            if jb:
                ct = bb.close_ts(ms)
                if ct:
                    ask, _ = bb.ask_bid_at(jb.get("candles") or [], ct - H * 3600)
                res = (jb.get("result") == "yes")
            row = {"date": os.path.basename(folder), "city": p.get("city"),
                   "om_gap": bf - om, "dir": direction, "ask": ask, "jb_hit": res}
            (a7 if (bf - om) >= 2 else ctrl).append(row)

    def rep(rows, label):
        n = len(rows)
        if not n:
            print(f"{label}: (none)"); return
        und = sum(1 for r in rows if r["dir"] == "under")
        hit = sum(1 for r in rows if r["dir"] == "hit")
        ovr = sum(1 for r in rows if r["dir"] == "over")
        print(f"{label}: N={n} | UNDER {100*und/n:.0f}% · hit {100*hit/n:.0f}% · over {100*ovr/n:.0f}%")
        # trade EV on the just-below bucket (where priced)
        tr = [r for r in rows if r["ask"] and 0 < r["ask"] < 100 and r["jb_hit"] is not None]
        if tr:
            ev = st.mean((100 - r["ask"]) if r["jb_hit"] else -r["ask"] for r in tr)
            wr = 100 * sum(r["jb_hit"] for r in tr) / len(tr)
            print(f"   just-below-bucket trade: N={len(tr)} win {wr:.0f}% avg ask "
                  f"{st.mean(r['ask'] for r in tr):.0f}c EV {ev:+.1f}c")

    print("A7 TEST — does OM-below-floor predict an UNDER miss, and can you trade it?\n")
    rep(a7, "OM >=2F BELOW floor (A7 fires)")
    rep([r for r in a7 if r["om_gap"] >= 3], "  subset OM >=3F below")
    rep(ctrl, "control (OM not >=2F below)")
    print("\nA7 firing days (direction of the actual high vs his box):")
    for r in sorted(a7, key=lambda x: x["date"]):
        ask = f"{r['ask']}c" if r["ask"] else "n/a"
        print(f"  {r['date']} {r['city']:<13} OM {r['om_gap']:.0f}F below | high came in {r['dir'].upper():<5} "
              f"| just-below bucket ask {ask} {'(paid)' if r['jb_hit'] else ''}")


if __name__ == "__main__":
    main()
