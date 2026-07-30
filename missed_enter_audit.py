"""Audit why bot didn't trade Maxwell's ENTER picks.

For each day, cross-reference decisions.json ENTER picks with live-trades.jsonl
ORDER_PLACED events. For each missed ENTER, show SKIP_ORDER / WAIT / failure
reasons logged for that city.

Output: prints summary table + per-pick reasons.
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
    days = sorted(p.name for p in REPORTS.iterdir() if p.is_dir() and p.name.count("-") == 2)
    reason_buckets: dict[str, int] = defaultdict(int)
    missed_total = 0
    per_day_lines = []

    for dn in days:
        folder = REPORTS / dn
        decisions_path = folder / "decisions.json"
        trades_path = folder / "live-trades.jsonl"
        if not decisions_path.exists():
            continue
        decisions = json.loads(decisions_path.read_text(encoding="utf-8"))
        trades = load_jsonl(trades_path)
        enter_cities = {p["city"] for p in (decisions.get("positions") or [])
                        if p.get("action") == "ENTER"}
        traded_cities = {e.get("city") for e in trades
                         if e.get("type") == "ORDER_PLACED"}
        missed = sorted(enter_cities - traded_cities)
        if not missed:
            continue
        # For each missed city, collect every log event mentioning it
        per_day_lines.append(f"\n=== {dn} ===")
        for city in missed:
            missed_total += 1
            # Find every event with this city
            city_events = [e for e in trades if e.get("city") == city]
            # Take the LAST status-bearing event (skip, wait, fail)
            reasons = [
                f"{e['type']}: {e.get('reason') or e.get('note') or ''}"[:90]
                for e in city_events
                if e.get("type") in ("SKIP_ORDER", "WAIT", "ORDER_FAILED",
                                     "CANCEL_STALE", "EXIT_FAILED", "DRY_RUN_ORDER",
                                     "ENTER_DOWNGRADE")
            ]
            last = reasons[-1] if reasons else "(no log lines — pipeline likely didn't reach live_trader)"
            # Categorize
            cat = "PIPELINE_NOT_REACHED"
            for r in reasons:
                if "not yet at" in r: cat = "TRIGGER_NEVER_HIT"
                elif "no live Kalshi" in r: cat = "NO_KALSHI_PRICE"
                elif "balance" in r.lower(): cat = "BALANCE_LOW"
                elif "could not parse" in r: cat = "BAD_TRIGGER"
                elif "matrix said" in r: cat = "GATE_NON_ENTER"
                elif "already traded" in r: cat = "ALREADY_TRADED"
                elif "size" in r.lower() or "minimum" in r.lower(): cat = "SIZE_TOO_SMALL"
                elif "DRY_RUN" in r: cat = "DRY_RUN_BLOCKED"
            reason_buckets[cat] += 1
            per_day_lines.append(f"  {city:<14} → {cat:<22} last: {last[:60]}")

    print(f"Total missed ENTER picks: {missed_total}\n")
    print("By category:")
    for cat, n in sorted(reason_buckets.items(), key=lambda x: -x[1]):
        print(f"  {cat:<22} {n}")
    print()
    for line in per_day_lines:
        print(line)


if __name__ == "__main__":
    main()
