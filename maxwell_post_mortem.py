"""Maxwell post-mortem: per-day Maxwell pick vs actual settlement.

For each day's PDF picks (regardless of bot trading), check whether the
box settled YES on Kalshi. Tracks Maxwell's daily hit rate over time.

Output: C:\\Reports\\PurpleSalmon\\maxwell-post-mortem.md
"""
import json
from collections import defaultdict
from datetime import date
from pathlib import Path

import requests

from kalshi_live_prices import CITY_TO_SERIES, event_ticker as _evt

REPORTS = Path(r"C:\Reports\PurpleSalmon")


def fetch_event(evt: str) -> list[dict]:
    try:
        r = requests.get(f"https://api.elections.kalshi.com/v1/events/{evt}",
                         timeout=10, headers={"Accept": "application/json"})
        if r.status_code != 200:
            return []
        d = r.json()
        return (d.get("event") or d).get("markets") or []
    except Exception:
        return []


def settled_high_box(markets: list[dict]) -> tuple[str | None, float | None]:
    """Return (label, midpoint) of the box that settled YES."""
    for m in markets:
        if m.get("strike_type") != "between":
            continue
        sv = m.get("settlement_value_centicents")
        last = m.get("last_price")
        if sv == 10000 or (sv is None and last and last >= 95):
            f = m.get("floor_strike"); c = m.get("cap_strike")
            if f is not None and c is not None:
                return f"{int(f)}-{int(c)}", (float(f) + float(c)) / 2
    return None, None


def per_day(d: date) -> dict | None:
    folder = REPORTS / d.isoformat()
    decisions_path = folder / "decisions.json"
    if not decisions_path.exists():
        return None
    decisions = json.loads(decisions_path.read_text(encoding="utf-8"))
    picks = decisions.get("positions") or []
    if not picks:
        return None
    out_picks = []
    for p in picks:
        city = p.get("city")
        action = p.get("action")
        floor = p.get("box_floor_f")
        ceil = p.get("box_ceiling_f")
        score = p.get("score")
        threshold = p.get("threshold")
        if not city or floor is None or ceil is None:
            continue
        series = CITY_TO_SERIES.get(city)
        if not series:
            continue
        evt = _evt(series, d)
        markets = fetch_event(evt)
        actual_box, actual_mid = settled_high_box(markets)
        # Does Maxwell's range cover the actual? floor..ceiling inclusive
        hit = False
        if actual_mid is not None:
            if floor - 0.5 <= actual_mid <= ceil + 0.5:
                hit = True
        out_picks.append({
            "city": city,
            "action": action,
            "box": f"{floor}-{ceil}",
            "score": score,
            "threshold": threshold,
            "actual_box": actual_box or "?",
            "hit": hit,
            "settled": actual_box is not None,
        })
    return {"date": d.isoformat(), "picks": out_picks}


def main() -> None:
    days = sorted(p.name for p in REPORTS.iterdir() if p.is_dir() and p.name.count("-") == 2)
    all_days = []
    for dn in days:
        try:
            d = date.fromisoformat(dn)
        except Exception:
            continue
        rec = per_day(d)
        if rec:
            all_days.append(rec)

    lines = ["# Maxwell Post-Mortem", "",
             "_Maxwell's PDF picks (regardless of bot execution) vs actual Kalshi settlement._",
             "",
             f"_Generated {__import__('datetime').datetime.now().isoformat(timespec='seconds')}_",
             ""]

    # Per-day detail
    for rec in all_days:
        d = rec["date"]
        picks = rec["picks"]
        # Group by action: count ENTER hits separately from WATCH/SKIP
        enter_picks = [p for p in picks if p["action"] == "ENTER"]
        enter_hits = sum(1 for p in enter_picks if p["hit"])
        enter_total = sum(1 for p in enter_picks if p["settled"])
        lines.append(f"## {d}  ·  ENTER {enter_hits}/{enter_total}")
        lines.append("")
        lines.append("| City | Box | Action | Score | Actual won | Verdict |")
        lines.append("|------|-----|--------|-------|-----------|---------|")
        for p in picks:
            verdict = "✅ HIT" if p["hit"] else ("❌ MISS" if p["settled"] else "open")
            lines.append(
                f"| {p['city']} | {p['box']} | {p['action']} | "
                f"{p['score']}/{p['threshold']} | {p['actual_box']} | {verdict} |"
            )
        lines.append("")

    # Aggregate stats
    lines.append("## Aggregate (Maxwell himself, ENTER picks only)")
    lines.append("")
    total_enter_hits = 0
    total_enter_settled = 0
    total_all_hits = 0
    total_all_settled = 0
    for rec in all_days:
        for p in rec["picks"]:
            if not p["settled"]:
                continue
            total_all_settled += 1
            if p["hit"]:
                total_all_hits += 1
            if p["action"] == "ENTER":
                total_enter_settled += 1
                if p["hit"]:
                    total_enter_hits += 1
    if total_enter_settled:
        rate = 100 * total_enter_hits / total_enter_settled
        lines.append(f"- **ENTER hit rate: {total_enter_hits}/{total_enter_settled} = {rate:.1f}%**")
    if total_all_settled:
        rate_all = 100 * total_all_hits / total_all_settled
        lines.append(f"- All-picks hit rate (incl WATCH/SKIP): {total_all_hits}/{total_all_settled} = {rate_all:.1f}%")
    lines.append("")
    lines.append(f"_Maxwell's claimed season average: ~82%_")
    lines.append("")

    # Per-margin-tier breakdown
    lines.append("## By action tier")
    lines.append("")
    lines.append("| Tier | Hits/Settled | Rate |")
    lines.append("|------|--------------|------|")
    by_action: dict[str, list[bool]] = defaultdict(list)
    for rec in all_days:
        for p in rec["picks"]:
            if p["settled"]:
                by_action[p["action"]].append(p["hit"])
    for action in ("ENTER", "WATCH", "SKIP"):
        results = by_action.get(action, [])
        if not results:
            continue
        rate = 100 * sum(results) / len(results)
        lines.append(f"| {action} | {sum(results)}/{len(results)} | {rate:.1f}% |")

    out_path = REPORTS / "maxwell-post-mortem.md"
    out_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"wrote {out_path}")


if __name__ == "__main__":
    main()
