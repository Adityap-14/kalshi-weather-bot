"""Price-trajectory audit for missed ENTER picks.

For each missed Maxwell ENTER, pull the day's kalshi-history.jsonl and show
the ask price evolution. Tells us whether pre-trigger entry would have caught
the trade at a cheap price (real edge) or whether the box already opened at
80-100¢ (no edge to capture).

Output: prints per-pick trajectory + verdict.
"""
import json
from datetime import date as _date
from pathlib import Path

from kalshi_live_prices import CITY_TO_SERIES, event_ticker as _evt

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


def find_matching_ticker(history: list[dict], city: str, floor_f: int, ceiling_f: int) -> str | None:
    """Find a Kalshi ticker in history that matches the box. Box covers
    floor..ceiling so any ticker midpoint between floor and ceiling counts."""
    series = CITY_TO_SERIES.get(city)
    if not series:
        return None
    candidates = set()
    for rec in history:
        t = rec.get("ticker") or ""
        if not t.startswith(series + "-"):
            continue
        # Box ticker fmt e.g. ...-B89.5 → midpoint 89.5 (covers 89-90)
        if "-B" not in t:
            continue
        try:
            mid = float(t.rsplit("-B", 1)[1])
        except Exception:
            continue
        if floor_f - 0.5 <= mid <= ceiling_f + 0.5:
            candidates.add(t)
    # Return any — we'll show all in the trajectory
    return sorted(candidates)


def main() -> None:
    days = sorted(p.name for p in REPORTS.iterdir() if p.is_dir() and p.name.count("-") == 2)
    findings = []  # (dn, city, opening_ask, peak_ask, final_ask, verdict)

    for dn in days:
        folder = REPORTS / dn
        decisions_path = folder / "decisions.json"
        trades_path = folder / "live-trades.jsonl"
        history_path = folder / "kalshi-history.jsonl"
        if not decisions_path.exists() or not history_path.exists():
            continue
        decisions = json.loads(decisions_path.read_text(encoding="utf-8"))
        trades = load_jsonl(trades_path)
        history = load_jsonl(history_path)
        enter_cities = {p["city"]: p for p in (decisions.get("positions") or [])
                        if p.get("action") == "ENTER"}
        traded_cities = {e.get("city") for e in trades if e.get("type") == "ORDER_PLACED"}
        missed = sorted(set(enter_cities.keys()) - traded_cities)
        if not missed:
            continue
        for city in missed:
            pick = enter_cities[city]
            floor_f = int(pick.get("box_floor_f") or 0)
            ceil_f = int(pick.get("box_ceiling_f") or 0)
            tickers = find_matching_ticker(history, city, floor_f, ceil_f)
            if not tickers:
                findings.append((dn, city, None, None, None, "NO_HISTORY", []))
                continue
            for tkr in tickers:
                records = [r for r in history if r.get("ticker") == tkr]
                if not records:
                    continue
                records.sort(key=lambda r: r.get("ts") or "")
                asks = [(r.get("ts", "")[11:16], r.get("yes_ask_cents")) for r in records
                        if r.get("yes_ask_cents") is not None]
                if not asks:
                    continue
                opening = asks[0]
                peak = max(asks, key=lambda x: x[1])
                final = asks[-1]
                # Verdict: was there a window to buy cheap?
                cheap_window = [(t, a) for t, a in asks if a <= 60]
                if opening[1] <= 50 and final[1] >= 90:
                    verdict = "PRE_TRIG_EDGE"  # opened cheap, ran up — pre-trigger would have caught it
                elif opening[1] <= 70 and cheap_window:
                    verdict = "MILD_EDGE"  # affordable at open
                elif opening[1] >= 80:
                    verdict = "NO_EDGE"  # opened expensive
                else:
                    verdict = "MIXED"
                findings.append((dn, city, opening, peak, final, verdict, tkr))

    # Print summary
    print(f"\n{'DATE':<12} {'CITY':<14} {'TICKER':<26} {'OPEN':>8} {'PEAK':>8} {'FINAL':>8} VERDICT")
    print("-" * 100)
    verdict_counts: dict[str, int] = {}
    for f in findings:
        dn, city, op, pk, fi, verdict, tkr = f
        verdict_counts[verdict] = verdict_counts.get(verdict, 0) + 1
        op_str = f"{op[1]}c@{op[0]}" if op else "?"
        pk_str = f"{pk[1]}c@{pk[0]}" if pk else "?"
        fi_str = f"{fi[1]}c@{fi[0]}" if fi else "?"
        tkr_short = tkr[-26:] if isinstance(tkr, str) else "?"
        print(f"{dn:<12} {city:<14} {tkr_short:<26} {op_str:>8} {pk_str:>8} {fi_str:>8} {verdict}")
    print()
    print("Verdict tally:")
    for v, n in sorted(verdict_counts.items(), key=lambda x: -x[1]):
        print(f"  {v:<18} {n}")


if __name__ == "__main__":
    main()
