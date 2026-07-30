"""Reconcile paper book P&L vs real (live_trader) P&L.

Paper book = simulated positions assuming perfect execution (no slippage,
no missed entries, no fill failures).
Real = actual Kalshi fills from pick-outcomes.jsonl.

Difference = execution drag — captures cost of:
- Slippage (limit price vs actual fill)
- Missed entries (limit didn't fill at all)
- Late stops (price moved past threshold before bot reacted)
- Fees (paper assumes 0, real has Kalshi fees)

Output: C:\\Reports\\PurpleSalmon\\execution-drag.md
"""
import json
from collections import defaultdict
from pathlib import Path

REPORTS = Path(r"C:\Reports\PurpleSalmon")


def load_jsonl(p: Path) -> list[dict]:
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except Exception:
            pass
    return out


def main() -> None:
    pick_outcomes = load_jsonl(REPORTS / "pick-outcomes.jsonl")
    by_date_real: dict[str, float] = defaultdict(float)
    by_date_real_fees: dict[str, float] = defaultdict(float)
    for r in pick_outcomes:
        d = r.get("date", "?")
        by_date_real[d] += float(r.get("realized_pl") or 0)
        # fees not in pick-outcomes; estimate at 1% of fill cost
        try:
            fill_p = r.get("fill_price_c") or 0
            cnt = r.get("fill_count") or 0
            by_date_real_fees[d] += 0.01 * cnt  # 1¢/contract fee estimate
        except Exception:
            pass

    by_date_paper: dict[str, float] = {}
    for p in sorted(REPORTS.glob("*/paper-book.json")):
        d = p.parent.name
        try:
            book = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        by_date_paper[d] = float(book.get("realized_pl_dollars") or 0)

    # Combine
    all_dates = sorted(set(by_date_real.keys()) | set(by_date_paper.keys()))

    lines = ["# Execution Drag Report", "",
             "_Comparison of paper-watcher simulated P&L vs actual live_trader fills._", ""]
    lines.append("| Date | Paper P&L | Real P&L | Real Fees | Drag (paper − real) |")
    lines.append("|------|-----------|----------|-----------|---------------------|")
    total_paper = 0.0
    total_real = 0.0
    total_fees = 0.0
    for d in all_dates:
        paper = by_date_paper.get(d, 0)
        real = by_date_real.get(d, 0)
        fees = by_date_real_fees.get(d, 0)
        drag = paper - real
        total_paper += paper
        total_real += real
        total_fees += fees
        lines.append(f"| {d} | ${paper:+.2f} | ${real:+.2f} | ${fees:.2f} | ${drag:+.2f} |")

    lines.append(f"| **TOTAL** | **${total_paper:+.2f}** | **${total_real:+.2f}** | **${total_fees:.2f}** | **${total_paper - total_real:+.2f}** |")

    lines.append("")
    lines.append("## Interpretation")
    lines.append("")
    lines.append("**WARNING:** Raw paper vs real P&L is NOT pure execution drag. Major confounders:")
    lines.append("")
    lines.append("1. **Sizing scale.** Paper book may use Maxwell's hypothetical $1000 book sizing")
    lines.append("   (e.g., 30 contracts/pick). Real bot uses $2 cap (5 contracts/pick at 40¢ fill).")
    lines.append("   So paper P&L is ~6-10× what real CAN achieve at our balance.")
    lines.append("")
    lines.append("2. **Kill switch days.** On 5/19 paper bought 5 picks; real bot was kill-switched")
    lines.append("   off all day. That's missed opportunity, not execution drag.")
    lines.append("")
    lines.append("3. **Matrix differences.** Paper uses old matrix snapshot; real uses current.")
    lines.append("")
    lines.append("**True execution drag** (slippage, missed fills, late stops) is much smaller and harder")
    lines.append("to isolate from this raw comparison. Needs per-pick attribution.")
    lines.append("")
    if total_fees > 0.5:
        lines.append(f"- Fees-only drag: ${total_fees:.2f}")
    lines.append("")
    lines.append("**For meaningful execution drag, future work needed:**")
    lines.append("- Normalize paper sizing to match real per-position cap")
    lines.append("- Exclude kill-switch days from comparison")
    lines.append("- Per-pick comparison: paper fill price vs real fill price for SAME pick")

    out_path = REPORTS / "execution-drag.md"
    out_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"wrote {out_path}")
    print()
    print(f"Total paper: ${total_paper:+.2f}")
    print(f"Total real:  ${total_real:+.2f}")
    print(f"Drag:        ${total_paper - total_real:+.2f}")


if __name__ == "__main__":
    main()
