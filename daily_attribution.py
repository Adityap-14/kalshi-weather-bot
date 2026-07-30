"""Daily P&L attribution report.

Pulls together all data sources into one daily summary:
- Pick outcomes (P&L per trade with attribution)
- Stop effectiveness (PROTECTIVE/LATE/UNNECESSARY counts)
- Strategy attribution (matrix_enter vs anchor_override vs arb)
- Correlation alerts
- Balance changes
- Pipeline health (Pavlov fails, LLM fallbacks)

Run after settlement (~6 PM local). Generates daily-attribution-{date}.md.
"""
import json
from collections import defaultdict
from datetime import date as _date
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


def render_day(d: _date) -> str:
    iso = d.isoformat()
    folder = REPORTS / iso
    if not folder.exists():
        return ""

    # Pick outcomes for this date
    all_outcomes = load_jsonl(REPORTS / "pick-outcomes.jsonl")
    day_outcomes = [r for r in all_outcomes if r.get("date") == iso]

    # Canonical trade ledger for same-day fees and local P&L reconciliation.
    all_trades = load_jsonl(REPORTS / "trade-ledger.jsonl")
    day_trades = [r for r in all_trades if r.get("date") == iso]

    # Balance history for this date
    all_bal = load_jsonl(REPORTS / "balance-history.jsonl")
    day_bal = [r for r in all_bal if r.get("ts", "").startswith(iso)]

    # LLM perf for this date
    all_llm = load_jsonl(REPORTS / "llm-performance.jsonl")
    day_llm = [r for r in all_llm if r.get("ts", "").startswith(iso)]

    # Correlation alerts for this date
    corr_path = folder / "correlation-alert.json"
    try:
        corr = json.loads(corr_path.read_text(encoding="utf-8")) if corr_path.exists() else {}
    except Exception:
        corr = {}

    # Pipeline log for this date
    pipeline_log = Path(r"C:\Reports\pipeline.log")
    pipeline_lines = []
    if pipeline_log.exists():
        for line in pipeline_log.read_text(encoding="utf-8").splitlines():
            if line.startswith(f"[{iso}"):
                pipeline_lines.append(line)
    failures = [L for L in pipeline_lines if "FAIL" in L or "WARN" in L or "ERROR" in L]

    lines = [f"# Daily Attribution — {iso}", ""]

    # P&L summary.
    # pick-outcomes.jsonl is only written at next-morning settlement, so a
    # same-day (22:00) run has an empty day_outcomes and used to print $0.00.
    # Use balance-history's live realized_today as the headline pre-settlement,
    # and switch to the attributed outcomes sum once settled rows exist.
    outcomes_pl = sum(float(r.get("realized_pl") or 0) for r in day_outcomes)
    ledger_rows_with_pl = [r for r in day_trades if r.get("net_pl_dollars") is not None]
    ledger_pl = sum(float(r.get("net_pl_dollars") or 0) for r in ledger_rows_with_pl)
    ledger_fees = sum(float(r.get("fees_dollars") or 0) for r in day_trades)
    total_fees = ledger_fees or sum(float(r.get("fees") or 0) for r in day_outcomes)
    day_bal_sorted = sorted(day_bal, key=lambda r: r.get("ts", ""))
    realized_today = (
        float(day_bal_sorted[-1].get("realized_today") or 0) if day_bal_sorted else None
    )
    if ledger_rows_with_pl:
        total_pl, pl_src = ledger_pl, "trade ledger"
    elif day_outcomes:
        total_pl, pl_src = outcomes_pl, "settled"
    elif realized_today is not None:
        total_pl, pl_src = realized_today, "live, pre-settlement"
    else:
        total_pl, pl_src = 0.0, "no data"
    lines.append(f"## P&L: ${total_pl:+.2f}  (fees ${total_fees:.2f}) — {pl_src}")
    if day_trades and any(not r.get("fees_known") for r in day_trades):
        lines.append("")
        lines.append("_Some historical exit fees are unknown because older exit responses were not logged._")
    lines.append("")

    # By strategy
    by_strat: dict[str, dict] = defaultdict(lambda: {"count": 0, "pl": 0.0})
    for r in day_outcomes:
        tag = r.get("strategy_tag") or "?"
        by_strat[tag]["count"] += 1
        by_strat[tag]["pl"] += float(r.get("realized_pl") or 0)
    if by_strat:
        lines.append("### By strategy")
        for tag, v in sorted(by_strat.items(), key=lambda x: -x[1]["pl"]):
            lines.append(f"- **{tag}**: {v['count']} picks, P&L ${v['pl']:+.2f}")
        lines.append("")

    # Stop effectiveness
    by_stop: dict[str, int] = defaultdict(int)
    saved = 0.0
    for r in day_outcomes:
        eff = r.get("stop_effect") or "NONE"
        by_stop[eff] += 1
        saved += float(r.get("stop_saved_dollars") or 0)
    if any(by_stop.values()):
        lines.append("### Stop effectiveness")
        for eff in ("PROTECTIVE", "LATE", "UNNECESSARY", "NONE"):
            if by_stop.get(eff):
                lines.append(f"- {eff}: {by_stop[eff]}")
        lines.append(f"- **Saved by stops: ${saved:+.2f}**")
        lines.append("")

    # Per-pick detail
    if day_outcomes:
        lines.append("### Picks")
        lines.append("| City | V7 | Tier | Action | Fill | Exit | Settle | P&L | Stop |")
        lines.append("|------|----|----|--------|------|------|--------|-----|------|")
        for r in day_outcomes:
            settle = "?"
            if r.get("settlement_value_cc") == 10000: settle = "YES"
            elif r.get("settlement_value_cc") == 0: settle = "NO"
            lines.append(
                f"| {r.get('city')} | {r.get('maxwell_v7')} | "
                f"{r.get('margin_tier')} | {r.get('matrix_action')} | "
                f"{r.get('fill_price_c')}c | {r.get('exit_price_c') or '-'}c | "
                f"{settle} | ${r.get('realized_pl'):+.2f} | "
                f"{r.get('stop_type') or '-'} ({r.get('stop_effect') or '-'}) |"
            )
        lines.append("")

    # Correlation alerts
    if corr.get("correlations"):
        lines.append("### Correlation alerts")
        for c in corr["correlations"]:
            lines.append(f"- **{c['type']}**: {c.get('risk', '')}")
        lines.append(f"- Max correlated loss: ${corr.get('max_correlated_loss_dollars', 0):.2f}")
        lines.append("")

    # Balance change
    if day_bal:
        start = day_bal[0].get("total")
        end = day_bal[-1].get("total")
        if start is not None and end is not None:
            lines.append(f"### Balance: ${start:.2f} → ${end:.2f}  (delta ${end - start:+.2f})")
            lines.append("")

    # LLM calls
    if day_llm:
        n_success = sum(1 for r in day_llm if r.get("success"))
        n_fail = len(day_llm) - n_success
        avg_lat = sum(r.get("latency_s") or 0 for r in day_llm if r.get("success")) / max(n_success, 1)
        total_tok_in = sum(r.get("input_tokens") or 0 for r in day_llm)
        total_tok_out = sum(r.get("output_tokens") or 0 for r in day_llm)
        lines.append(f"### LLM: {n_success} ok / {n_fail} fail, avg {avg_lat:.1f}s, tokens in={total_tok_in} out={total_tok_out}")
        lines.append("")

    # Pipeline health
    if failures:
        lines.append(f"### Pipeline issues ({len(failures)})")
        for L in failures[:10]:
            lines.append(f"- `{L}`")
        if len(failures) > 10:
            lines.append(f"- ... +{len(failures)-10} more")
        lines.append("")

    return "\n".join(lines)


def main() -> int:
    today = _date.today()
    body = render_day(today)
    if not body:
        print(f"no data for {today}")
        return 0
    out_path = REPORTS / today.isoformat() / "daily-attribution.md"
    out_path.write_text(body, encoding="utf-8")
    print(f"wrote {out_path}")
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
