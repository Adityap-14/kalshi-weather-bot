"""Definitive box hit-rate: LIVE Kalshi settlement, edge buckets counted. READ-ONLY.

Settles every APPROVED box against the live Kalshi YES bucket (api), counting
days where the high landed in an edge bucket (<=X / >=X) as box MISSES (his box
is a middle range). Dedupes API calls per (series,date). Reports primary leg,
alt leg, box hit, EV, Kelly, train/test.
"""
from __future__ import annotations
import glob, os, json, statistics as st
from datetime import datetime
import big_maxwell_backtest as bm
import pavlov_agent_settle as pas

REPORTS = r"C:\Reports\PurpleSalmon"


def bucket_value(yb):
    """Representative high for a YES bucket (floor,cap); edge buckets use present strike."""
    if yb is None:
        return None
    f, c = yb
    if f is not None and c is not None:
        return (f + c) / 2.0
    return c if c is not None else f


def main():
    cache = {}  # (series, date) -> yb
    rows = []
    for folder in sorted(glob.glob(os.path.join(REPORTS, "2026-*"))):
        name = os.path.basename(folder)
        try:
            d = datetime.strptime(name, "%Y-%m-%d").date()
        except ValueError:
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
            city = p.get("city")
            series = pas.CITY_SERIES.get(city)
            if not series:
                continue
            key = (series, name)
            if key not in cache:
                cache[key] = pas.winning_bucket(series, d)
            yb = cache[key]
            val = bucket_value(yb)
            if val is None:
                continue
            bf, bc = p.get("box_floor_f"), p.get("box_ceiling_f")
            if None in (bf, bc):
                continue
            pf, pc = p.get("momentum_primary_leg_floor_f"), p.get("momentum_primary_leg_ceiling_f")
            af, ac = p.get("momentum_alt_leg_floor_f"), p.get("momentum_alt_leg_ceiling_f")
            box_hit = bf <= val <= bc
            prim = (None not in (pf, pc)) and (pf <= val <= pc)
            alt = (None not in (af, ac)) and (af <= val <= ac)
            rows.append({"date": name, "box_hit": box_hit, "prim": prim, "alt": alt,
                         "has_legs": None not in (pf, pc, af, ac),
                         "cost": p.get("kalshi_box_cost_cents"),
                         "edge": yb[0] is None or yb[1] is None})
    n = len(rows)
    print(f"Settled boxes (LIVE Kalshi, edge buckets included): {n}")
    print(f"  days high landed in an EDGE bucket (auto-miss for a middle box): "
          f"{sum(r['edge'] for r in rows)}")
    bh = sum(r["box_hit"] for r in rows)
    print(f"\nBOX hit (high in his stated box range): {bh}/{n} = {100*bh/n:.0f}%")
    legrows = [r for r in rows if r["has_legs"]]
    if legrows:
        m = len(legrows)
        print(f"PRIMARY leg hit: {sum(r['prim'] for r in legrows)}/{m} = {100*sum(r['prim'] for r in legrows)/m:.0f}%  (where leg fields exist)")
        print(f"ALT leg hit:     {sum(r['alt'] for r in legrows)}/{m} = {100*sum(r['alt'] for r in legrows)/m:.0f}%")
    cr = [r for r in rows if r["cost"] and 0 < r["cost"] < 100]
    if cr:
        p = sum(r["box_hit"] for r in cr) / len(cr)
        C = st.mean(r["cost"] for r in cr)
        b = (100 - C) / C
        f = p - (1 - p) / b
        net = st.mean(((100 - r["cost"]) - round(0.07 * (100 - r["cost"]))) if r["box_hit"]
                      else (-r["cost"]) for r in cr)
        print(f"\nPriced boxes N={len(cr)}: hit {100*p:.0f}%, avg cost {C:.0f}c")
        print(f"  GROSS EV = 100*p - C = {100*p-C:+.1f}c/box")
        print(f"  NET EV (after ~7% fee) = {net:+.1f}c/box")
        print(f"  Kelly f* = {f:+.2f} -> {'bet 0 (negative edge)' if f<=0 else str(round(f*100))+'% of bankroll'}")
        ds = sorted(set(r["date"] for r in cr))
        md = ds[len(ds)//2]
        for lbl, sub in [("TRAIN", [r for r in cr if r["date"] < md]),
                         ("TEST", [r for r in cr if r["date"] >= md])]:
            if sub:
                pp = sum(r["box_hit"] for r in sub)/len(sub)
                CC = st.mean(r["cost"] for r in sub)
                print(f"  {lbl}: N={len(sub)} hit {100*pp:.0f}% cost {CC:.0f}c grossEV {100*pp-CC:+.1f}c")


if __name__ == "__main__":
    main()
