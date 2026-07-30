"""Maxwell BOX calibration — pdf-based. READ-ONLY.

Tests the user's hypothesis directly: "if we only take his boxes that have a
margin (cost < 100), and he hits ~80%, that's profit."

For every APPROVED pick in pdf-extraction-cache.json across all days, take HIS
published box (primary leg + alt leg = box_floor..box_ceiling) and HIS box cost
(kalshi_box_cost_cents). Settle the box against real Kalshi settlement: the box
HITS if the day's settled YES bucket lands in either leg. Then bin by box-cost
band and by his margin_tier.

  - If his CHEAP boxes hit >> their cost  -> his forecast beats the market ->
    selecting margin boxes is real edge (user is right).
  - If hit% ~ cost% in every band, train and test -> he's priced fairly, the
    80% lives only on expensive boxes, margin alone is not profit.

EV uses the user's own formula, gross of fees: EV = 100*hit% - cost. Fees only
make it worse. Reuses big_maxwell_backtest loaders + Kalshi candle/settlement cache.
"""

from __future__ import annotations

import glob
import json
import os
from collections import defaultdict
from datetime import datetime

import big_maxwell_backtest as bm

REPORTS = r"C:\Reports\PurpleSalmon"
OUT = os.path.join(REPORTS, "maxwell-box-calibration-report.md")
BANDS = [(0, 60), (60, 70), (70, 80), (80, 90), (90, 101)]


def leg_settled_yes(markets, floor_f, ceiling_f) -> bool | None:
    m = bm.match_leg(markets, floor_f, ceiling_f)
    if not m:
        return None
    return m.get("result") == "yes"


def collect() -> list[dict]:
    rows = []
    for folder in sorted(glob.glob(os.path.join(REPORTS, "2026-*"))):
        name = os.path.basename(folder)
        code = bm.datecode(name)
        if not code:
            continue
        ext_p = os.path.join(folder, "pdf-extraction-cache.json")
        if not os.path.exists(ext_p):
            continue
        try:
            ext = json.load(open(ext_p, encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        pos = [p for p in (ext.get("extraction") or {}).get("analyzed_positions") or []
               if p.get("pdf_status") == "APPROVED"]
        for p in pos:
            city = p.get("city")
            series = bm.CITY_SERIES.get(city)
            if not series:
                continue
            ev = bm.load_event(series, code)
            if not ev:
                continue
            ms = ev["markets"]
            # box cost: prefer his published box cost; else sum of leg prices
            cost = p.get("kalshi_box_cost_cents")
            if cost is None:
                pp, ap = p.get("momentum_primary_price_c"), p.get("momentum_alt_price_c")
                cost = (pp or 0) + (ap or 0) or None
            if not cost or cost <= 0 or cost >= 100:
                continue
            # settle the box: did either leg settle YES?
            prim = leg_settled_yes(ms, p.get("momentum_primary_leg_floor_f"),
                                   p.get("momentum_primary_leg_ceiling_f"))
            alt = leg_settled_yes(ms, p.get("momentum_alt_leg_floor_f"),
                                  p.get("momentum_alt_leg_ceiling_f"))
            # fall back to full-box range vs settled YES bucket if legs unmatched
            if prim is None and alt is None:
                bf, bc = p.get("box_floor_f"), p.get("box_ceiling_f")
                if bf is None or bc is None:
                    continue
                yes = next((m for m in ms if m.get("result") == "yes"
                            and m.get("strike_type") == "between"
                            and m.get("floor_strike") is not None), None)
                if not yes:
                    continue
                mid = (yes["floor_strike"] + yes["cap_strike"]) / 2
                hit = bf <= mid <= bc
            else:
                hit = bool(prim) or bool(alt)
            rows.append({
                "date": name, "month": code[2:5], "city": city,
                "cost": cost, "hit": hit, "tier": p.get("margin_tier") or "?",
            })
    return rows


def agg(rows):
    n = len(rows)
    if not n:
        return (0, 0.0, 0.0, 0.0)
    hits = sum(1 for r in rows if r["hit"])
    avg_cost = sum(r["cost"] for r in rows) / n
    hit_pct = 100 * hits / n
    gross_ev = hit_pct - avg_cost  # = 100*p - C
    return (n, avg_cost, hit_pct, gross_ev)


def band_table(rows, title):
    L = [f"## {title} (N={len(rows)})",
         "| Box cost band | N | Avg cost¢ | Realized hit% | hit−cost | Gross EV¢ |",
         "|---------------|---|-----------|---------------|----------|-----------|"]
    for lo, hi in BANDS:
        sub = [r for r in rows if lo <= r["cost"] < hi]
        n, ac, hp, ev = agg(sub)
        if n:
            L.append(f"| {lo}-{hi} | {n} | {ac:.0f} | {hp:.0f}% | {hp-ac:+.0f} | {ev:+.1f} |")
    return L


def main():
    rows = collect()
    L = ["# Maxwell BOX Calibration — his published boxes vs Kalshi settlement", ""]
    L.append(f"APPROVED boxes matched to Kalshi settlement: **{len(rows)}** over "
             f"{len(set(r['date'] for r in rows))} days, {len(set(r['city'] for r in rows))} cities.")
    L.append("Box HITS if the settled high lands in either of his two legs. "
             "Gross EV = 100×hit% − box cost (your formula; fees make it worse).")
    L.append("")
    if not rows:
        L.append("No matched boxes (need pdf-extraction-cache + kalshi_history cache overlap).")
        open(OUT, "w", encoding="utf-8").write("\n".join(L))
        print("\n".join(L)); return

    n, ac, hp, ev = agg(rows)
    L.append(f"**Overall: {hp:.0f}% hit at avg box cost {ac:.0f}¢ → gross EV {ev:+.1f}¢/box.**")
    L.append("")
    L += band_table(rows, "By box-cost band — ALL")
    L.append("")
    # train/test split by date median
    dates = sorted(set(r["date"] for r in rows))
    mid = dates[len(dates) // 2] if dates else None
    train = [r for r in rows if r["date"] < mid]
    test = [r for r in rows if r["date"] >= mid]
    L += band_table(train, "By box-cost band — TRAIN (early)")
    L.append("")
    L += band_table(test, "By box-cost band — TEST (late)")
    L.append("")
    # by margin tier
    L.append("## By his margin_tier")
    L.append("| Tier | N | Avg cost¢ | Hit% | Gross EV¢ |")
    L.append("|------|---|-----------|------|-----------|")
    byt = defaultdict(list)
    for r in rows:
        byt[r["tier"]].append(r)
    for t in sorted(byt, key=lambda x: -agg(byt[x])[3]):
        n, ac, hp, ev = agg(byt[t])
        L.append(f"| {t} | {n} | {ac:.0f} | {hp:.0f}% | {ev:+.1f} |")
    L.append("")
    L.append("## Read")
    L.append("If his cheap boxes (cost <80¢) show hit% clearly above cost in BOTH "
             "train and test, the 80%-hit-rate argument holds and margin selection "
             "is real edge. If hit% ≈ cost in every band, his win rate is just the "
             "box price — the 80% lives only on expensive boxes and margin ≠ profit.")
    open(OUT, "w", encoding="utf-8").write("\n".join(L))
    print("\n".join(L))
    print(f"\nWrote {OUT}")


if __name__ == "__main__":
    main()
