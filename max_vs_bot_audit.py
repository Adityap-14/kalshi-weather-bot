"""Compare Maxwell's published picks vs bot's actions across all days.

Outputs:
- Per-day table: Maxwell picks vs bot trades vs outcomes
- Aggregate stats: divergence patterns
"""
import json
import requests
from datetime import date
from pathlib import Path

from kalshi_live_prices import CITY_TO_SERIES, event_ticker as _evt

REPORTS = Path(r"C:\Reports\PurpleSalmon")


def settlement_for(city: str, d: date) -> dict | None:
    series = CITY_TO_SERIES.get(city)
    if not series:
        return None
    evt = _evt(series, d)
    try:
        r = requests.get(f"https://api.elections.kalshi.com/v1/events/{evt}",
                         timeout=8, headers={"Accept": "application/json"})
        if r.status_code != 200:
            return None
        data = r.json()
        for m in (data.get("event") or data).get("markets") or []:
            if m.get("strike_type") != "between":
                continue
            sv = m.get("settlement_value_centicents")
            last = m.get("last_price")
            f = m.get("floor_strike"); c = m.get("cap_strike")
            if sv == 10000 or (sv is None and last and last >= 95):
                if f is not None and c is not None:
                    return {"box": f"{int(f)}-{int(c)}", "mid": (float(f) + float(c)) / 2}
    except Exception:
        pass
    return None


def main() -> None:
    days = sorted(p.name for p in REPORTS.iterdir() if p.is_dir() and p.name.count("-") == 2)
    # Load pick outcomes for bot P&L
    outcomes_path = REPORTS / "pick-outcomes.jsonl"
    outcomes = []
    if outcomes_path.exists():
        for line in outcomes_path.read_text(encoding="utf-8").splitlines():
            try:
                outcomes.append(json.loads(line))
            except Exception:
                pass
    by_date_city: dict[tuple[str, str], list[dict]] = {}
    for o in outcomes:
        key = (o.get("date"), o.get("city"))
        by_date_city.setdefault(key, []).append(o)

    print(f"{'DATE':<12} | {'CITY':<14} | {'MAX BOX':<10} | {'MAX V7':>6} | {'ACTION':<10} | {'WON':<10} | {'MAX':<7} | {'BOT $':<8} | NOTE")
    print("-" * 130)

    agg = {
        "max_picks_total": 0,
        "max_hits": 0,
        "max_misses": 0,
        "bot_traded": 0,
        "bot_total_pl": 0.0,
        "bot_missed_max_winners": 0,
        "bug_kills_winner": 0,
    }

    for dn in days:
        folder = REPORTS / dn
        dp = folder / "decisions.json"
        if not dp.exists():
            continue
        try:
            d_iso = date.fromisoformat(dn)
            d = json.loads(dp.read_text(encoding="utf-8"))
        except Exception:
            continue
        for p in d.get("positions") or []:
            city = p.get("city")
            action = p.get("action")
            bf = p.get("box_floor_f"); bc = p.get("box_ceiling_f")
            if not city or bf is None or bc is None or action == "HARD_BLOCK":
                continue
            agg["max_picks_total"] += 1
            v7 = p.get("pdf_v7_confidence")
            box = f"{int(bf)}-{int(bc)}"
            settle = settlement_for(city, d_iso)
            won = settle["box"] if settle else "?"
            max_hit = settle and (float(bf) - 0.5 <= settle["mid"] <= float(bc) + 0.5)
            if max_hit:
                agg["max_hits"] += 1
                max_verdict = "✅HIT"
            elif settle:
                agg["max_misses"] += 1
                max_verdict = "❌MISS"
            else:
                max_verdict = "?"
            # Bot's outcome for this pick
            bot_outs = by_date_city.get((dn, city), [])
            bot_pl = sum(o.get("realized_pl", 0) for o in bot_outs)
            note = ""
            if bot_outs:
                agg["bot_traded"] += 1
                agg["bot_total_pl"] += bot_pl
                for o in bot_outs:
                    if o.get("stop_effect") == "UNNECESSARY":
                        note = "BUG: stop killed winner"
                        agg["bug_kills_winner"] += 1
                        break
            else:
                if max_hit:
                    agg["bot_missed_max_winners"] += 1
                    note = "BOT MISSED — Maxwell won this"
            bot_str = f"${bot_pl:+.2f}" if bot_outs else "no trade"
            print(f"{dn:<12} | {city:<14} | {box:<10} | {v7:>6} | {action:<10} | {won:<10} | {max_verdict:<7} | {bot_str:<8} | {note}")

    print("-" * 130)
    print()
    print(f"=== AGGREGATE across {len([d for d in days if (REPORTS/d/'decisions.json').exists()])} days ===")
    print(f"Maxwell picks: {agg['max_picks_total']}")
    print(f"  HIT: {agg['max_hits']}  MISS: {agg['max_misses']}")
    settled = agg['max_hits'] + agg['max_misses']
    if settled:
        print(f"  Maxwell hit rate: {100*agg['max_hits']/settled:.0f}%")
    print()
    print(f"Bot actually traded: {agg['bot_traded']}")
    print(f"  Bot total P&L: ${agg['bot_total_pl']:+.2f}")
    print(f"  Bugs killing winners: {agg['bug_kills_winner']}")
    print(f"  Bot missed Maxwell winners (didn't trade): {agg['bot_missed_max_winners']}")
    print()
    if agg['max_picks_total']:
        coverage = 100 * agg['bot_traded'] / agg['max_picks_total']
        print(f"Bot coverage of Maxwell's picks: {coverage:.0f}%")


if __name__ == "__main__":
    main()
