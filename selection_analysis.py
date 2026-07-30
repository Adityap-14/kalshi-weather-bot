"""Can we SELECT the winning subset of Maxwell's picks? READ-ONLY.

For every approved Maxwell pick we join his pick-time features (margin_tier,
expected_margin_cents, box cost, leg price) with the REAL market entry price and
REAL settlement, compute net P&L at the market ask (what a follower pays), then
test a small fixed set of selection filters.

Discipline: April = TRAIN (pick the filter), May = TEST (does it hold OOS?). We
evaluate only a handful of pre-chosen filters to limit overfitting, and we target
NET EV (after price+fees), not win rate — because likely picks are priced rich.

Requires the full kalshi_history candle cache (run kalshi_history_puller.py first).
"""

from __future__ import annotations

import glob
import json
import os
from collections import defaultdict

import big_backtest as bb
import big_maxwell_backtest as bm

REPORTS = r"C:\Reports\PurpleSalmon"
OUT = os.path.join(REPORTS, "selection-report.md")
DECISION_H = 12


def build_rows() -> list[dict]:
    rows = []
    for folder in sorted(glob.glob(os.path.join(REPORTS, "2026-*"))):
        name = os.path.basename(folder)
        code = bm.datecode(name)
        ext_p = os.path.join(folder, "pdf-extraction-cache.json")
        if not code or not os.path.exists(ext_p):
            continue
        try:
            ext = json.load(open(ext_p, encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        for p in (ext.get("extraction") or {}).get("analyzed_positions") or []:
            if p.get("pdf_status") != "APPROVED":
                continue
            series = bm.CITY_SERIES.get(p.get("city"))
            if not series:
                continue
            ev = bm.load_event(series, code)
            if not ev:
                continue
            leg = bm.match_leg(ev["markets"], p.get("momentum_primary_leg_floor_f"),
                               p.get("momentum_primary_leg_ceiling_f"))
            if not leg:
                continue
            ct = bb.close_ts(ev["markets"])
            ask = None
            if ct:
                ask, _ = bb.ask_bid_at(leg.get("candles") or [], ct - DECISION_H * 3600)
            if ask is None or ask <= 0 or ask >= 100:
                continue
            is_yes = leg.get("result") == "yes"
            net = (100 if is_yes else 0) - ask - bb.fee_cents(ask)
            bf, bc = p.get("box_floor_f"), p.get("box_ceiling_f")
            rows.append({
                "month": code[2:5], "city": p.get("city"),
                "tier": p.get("margin_tier"),
                "exp_margin": p.get("expected_margin_cents"),
                "box_cost": p.get("kalshi_box_cost_cents"),
                "box_width": (bc - bf) if (bf is not None and bc is not None) else None,
                "ask": ask, "is_yes": is_yes, "net": net,
            })
    return rows


def agg(rows: list[dict]):
    n = len(rows)
    if not n:
        return (0, 0.0, 0.0, 0.0)
    wins = sum(1 for r in rows if r["is_yes"])
    net = sum(r["net"] for r in rows)
    return (n, 100 * wins / n, net / n, net / 100)


# Pre-chosen filters (limited set to avoid overfitting).
FILTERS = {
    "ALL picks": lambda r: True,
    "tier=EXCELLENT": lambda r: r["tier"] == "EXCELLENT",
    "tier in EXCELLENT/GOOD": lambda r: r["tier"] in ("EXCELLENT", "GOOD"),
    "tier=FRAGILE (avoid?)": lambda r: r["tier"] == "FRAGILE",
    "exp_margin>=25": lambda r: (r["exp_margin"] or 0) >= 25,
    "exp_margin>=35": lambda r: (r["exp_margin"] or 0) >= 35,
    "box_cost<=60 (cheap)": lambda r: (r["box_cost"] or 99) <= 60,
    "ask<=40 (cheap leg)": lambda r: r["ask"] <= 40,
    "EXC/GOOD & ask<=50": lambda r: r["tier"] in ("EXCELLENT", "GOOD") and r["ask"] <= 50,
}


def section(title: str, rows: list[dict]) -> list[str]:
    L = [f"### {title}", "", "| Filter | N | Win% | EV ¢/ct | Net $ |",
         "|--------|---|------|---------|-------|"]
    for name, fn in FILTERS.items():
        n, w, ev, tot = agg([r for r in rows if fn(r)])
        L.append(f"| {name} | {n} | {w:.0f}% | {ev:+.1f} | {tot:+.2f} |")
    L.append("")
    return L


def main() -> None:
    rows = build_rows()
    apr = [r for r in rows if r["month"] == "APR"]
    may = [r for r in rows if r["month"] == "MAY"]

    L = ["# Selecting Maxwell's Winning Picks", ""]
    L.append(f"Matched picks (all cities w/ candle data): {len(rows)} "
             f"(APR={len(apr)}, MAY={len(may)}). Net P&L at market ask ~12h pre-close, "
             "after fees. Target = NET EV, not win rate.")
    L.append("")
    L += section("ALL DATA (in-sample — overfitting risk)", rows)
    L += section("TRAIN: April", apr)
    L += section("TEST: May (out-of-sample — the only number that counts)", may)
    L.append("## Read")
    L.append("A filter is only real if it is positive in BOTH April (train) and May "
             "(test) with non-trivial N. A filter that wins in April but dies in May "
             "is overfitting. Compare each filter's April vs May row.")
    open(OUT, "w", encoding="utf-8").write("\n".join(L))
    # console-safe (avoid unicode minus)
    print("\n".join(L).replace("−", "-").encode("ascii", "replace").decode())
    print(f"\nWrote {OUT}")


if __name__ == "__main__":
    main()
