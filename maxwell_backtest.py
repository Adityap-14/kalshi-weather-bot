"""Backtest Maxwell's PUBLISHED strategy — the edge verdict.

READ-ONLY analysis (no orders). For each recent V12-format PDF it parses the
per-city "MOMENTUM SINGLE: Primary" leg + entry price Maxwell publishes, looks
up the ACTUAL Kalshi settlement for that leg, and asks the only question that
matters: buying his named leg at his named price and holding to settlement, do
we beat the market after fees?

Key metric: mean(won - entry_price) with a t-stat / CI. If a contract that
settles YES with probability p was bought at price < p, that's real edge.

Usage:  python maxwell_backtest.py [--since 2026-05-16] [--fee-c 1]
Output: C:\\Reports\\PurpleSalmon\\maxwell-backtest.md
"""
from __future__ import annotations

import argparse
import calendar
import statistics
from pathlib import Path

from kalshi_live_prices import CITY_TO_SERIES
from replay import fetch_settlements
# Reuse the canonical, card-bounded momentum parser (single source of truth).
from decision_agent import read_pdf_text, parse_momentum_singles

REPORTS = Path(r"C:\Reports\PurpleSalmon")


def kalshi_event_ticker(city: str, day: str) -> str | None:
    """city + 'YYYY-MM-DD' -> e.g. 'KXHIGHTMIN-26MAY16'."""
    series = CITY_TO_SERIES.get(city)
    if not series:
        return None
    y, m, d = day.split("-")
    return f"{series}-{y[2:]}{calendar.month_abbr[int(m)].upper()}{int(d):02d}"


def settle_leg(city: str, day: str, floor_f: int) -> int | None:
    """Settlement of the B{floor+0.5} leg: 10000 (won) / 0 (lost) / None (unknown)."""
    evt = kalshi_event_ticker(city, day)
    if not evt:
        return None
    settlements = fetch_settlements(evt)
    mid = floor_f + 0.5
    for tkr, sv in settlements.items():
        if tkr.endswith(f"-B{mid}") and sv is not None:
            return sv
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2026-05-16", help="earliest YYYY-MM-DD (V12-format era)")
    ap.add_argument("--fee-c", type=float, default=1.0, help="per-side fee in cents")
    args = ap.parse_args()

    pdfs = sorted(REPORTS.glob("*/[!.]*.pdf"))
    rows, skipped = [], []
    for pdf in pdfs:
        day = pdf.parent.name
        if day < args.since:
            continue
        for city, rec in parse_momentum_singles(read_pdf_text(pdf)).items():
            floor_f, cap_f, entry = rec["primary_floor_f"], rec["primary_ceiling_f"], rec["primary_price_c"]
            sv = settle_leg(city, day, floor_f)
            if sv is None:
                skipped.append(f"{day} {city} {floor_f}-{cap_f} (no settlement)")
                continue
            won = 1 if sv == 10000 else 0
            pnl = (100 if won else 0) - entry - 2 * args.fee_c  # round-trip fee
            rows.append({"city": city, "floor_f": floor_f, "cap_f": cap_f, "day": day,
                         "won": won, "entry_c": entry, "pnl_c": pnl, "edge": won - entry / 100.0})

    lines = ["# Maxwell published-strategy backtest", ""]
    if not rows:
        lines.append("No parseable picks with settlements found.")
    else:
        n = len(rows)
        wins = sum(r["won"] for r in rows)
        total_pnl = sum(r["pnl_c"] for r in rows) / 100.0
        edges = [r["edge"] for r in rows]
        mean_edge = statistics.mean(edges)
        sd = statistics.stdev(edges) if n > 1 else 0.0
        se = sd / (n ** 0.5) if n > 1 else 0.0
        t = mean_edge / se if se else 0.0
        ci = (mean_edge - 1.96 * se, mean_edge + 1.96 * se)
        lines += [
            f"**N picks:** {n}  | **win rate:** {wins}/{n} = {wins/n:.0%}  | **avg entry:** {sum(r['entry_c'] for r in rows)/n:.1f}c",
            f"**Total P&L (after {args.fee_c}c/side fee):** {total_pnl:+.2f} units (per 1 contract/pick)",
            "",
            f"**Edge = mean(won - entry_price):** {mean_edge:+.3f}  (t={t:.2f}, 95% CI [{ci[0]:+.3f}, {ci[1]:+.3f}])",
            "",
            "Verdict: " + (
                "POSITIVE & significant — real edge at his entries." if mean_edge > 0 and abs(t) >= 2 else
                "positive but NOT significant (need more data)." if mean_edge > 0 else
                "ZERO/NEGATIVE — paying fair-or-worse value at his entries."),
            "",
            "| Day | City | Leg | Entry | Settled | P&L(c) | edge |",
            "|-----|------|-----|-------|---------|--------|------|",
        ]
        for r in rows:
            lines.append(f"| {r['day']} | {r['city']} | {r['floor_f']}-{r['cap_f']} | "
                         f"{r['entry_c']}c | {'WON' if r['won'] else 'lost'} | {r['pnl_c']:+.0f} | {r['edge']:+.2f} |")
    if skipped:
        lines += ["", f"_Skipped {len(skipped)} (no settlement): " + "; ".join(skipped[:12]) + "_"]

    out = REPORTS / "maxwell-backtest.md"
    out.write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines[:12]))
    print(f"\nwrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
