"""
pavlov_validator.py

Cross-checks every Pavlov card against our independent ground-truth sources:

  Pavlov field          vs       Ground truth source
  ─────────────────────    ─────────────────────────────────────────────
  ACTUAL HIGH (°F)         forecast-check.json station_obs.peak_so_far_f
  NWS (°F) [forecast]      forecast-check.json nws_high_f
  MKT IMPLIED (°F)         (Kalshi-derived — no clean equivalent)
  BOX COST (¢)             kalshi-prices.json yes_ask_cents on matching B-market
  limit_orders[*].price    kalshi-prices.json yes_ask_cents on that exact ticker

Output:
  C:\\Reports\\PurpleSalmon\\<today>\\pavlov-validation.json
  Per city: matches / discrepancies / overall trust score (0-100).
"""

import json
import sys
from datetime import date, datetime
from pathlib import Path

REPORTS_ROOT = Path(r"C:\Reports\PurpleSalmon")
ACTUAL_HIGH_TOLERANCE_F = 1.0
NWS_TOLERANCE_F = 1.0
BOX_COST_TOLERANCE_C = 5


def today_dir() -> Path:
    return REPORTS_ROOT / date.today().isoformat()


def load(name: str) -> dict | None:
    p = today_dir() / name
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def validate_card(card: dict, forecast: dict, kalshi: dict) -> dict:
    city = card.get("city")
    issues: list[dict] = []
    matches: list[dict] = []

    # --- ACTUAL HIGH (consensus of NWS+METAR+OM, not any single source) ---
    pavlov_actual = card.get("actual_high_f")
    city_data = forecast.get("cities", {}).get(city, {})
    cons = city_data.get("consensus_peak_f") or {}
    truth_actual = cons.get("median_f")
    if pavlov_actual is not None and truth_actual is not None:
        diff = pavlov_actual - truth_actual
        rec = {
            "field": "actual_high_f",
            "pavlov": pavlov_actual,
            "consensus_median": truth_actual,
            "source_values": cons.get("values"),
            "source_spread_f": cons.get("spread_f"),
            "diff": diff,
        }
        # Only flag if BOTH (a) Pavlov disagrees with median AND (b) sources
        # themselves agree (so median is reliable).
        if abs(diff) > ACTUAL_HIGH_TOLERANCE_F and cons.get("agree"):
            issues.append({**rec, "severity": "high"})
        elif abs(diff) > ACTUAL_HIGH_TOLERANCE_F:
            issues.append({**rec, "severity": "medium",
                           "note": "sources disagree among themselves too"})
        else:
            matches.append(rec)

    # --- NWS forecast ---
    pavlov_nws = card.get("nws_f")
    truth_nws = forecast.get("cities", {}).get(city, {}).get("nws_high_f")
    if pavlov_nws is not None and truth_nws is not None:
        diff = pavlov_nws - truth_nws
        rec = {"field": "nws_f", "pavlov": pavlov_nws,
               "truth": truth_nws, "diff": diff}
        if abs(diff) > NWS_TOLERANCE_F:
            issues.append({**rec, "severity": "medium"})
        else:
            matches.append(rec)

    # --- BOX COST / limit_orders prices vs live Kalshi ---
    for lo in card.get("limit_orders") or []:
        floor = lo.get("floor_f")
        cap = lo.get("ceiling_f")
        price_dollars = lo.get("price_dollars")
        if floor is None or price_dollars is None:
            continue
        price_cents = round(price_dollars * 100)
        # Find matching Kalshi market in this city
        cdata = (kalshi.get("by_city") or {}).get(city) or {}
        match_market = None
        for m in cdata.get("markets") or []:
            if m.get("strike_type") != "between":
                continue
            mf = m.get("floor_strike")
            mc = m.get("cap_strike")
            if mf is None or mc is None:
                continue
            if int(mf) == int(floor) and int(mc) == int(cap):
                match_market = m
                break
        if not match_market:
            continue
        truth_ask = match_market.get("yes_ask_cents")
        if truth_ask is None:
            continue
        diff = price_cents - truth_ask
        rec = {
            "field": f"limit_order_{floor}-{cap}",
            "pavlov_price_c": price_cents,
            "kalshi_ask_c": truth_ask,
            "diff_c": diff,
            "ticker": match_market.get("ticker"),
        }
        if abs(diff) > BOX_COST_TOLERANCE_C:
            issues.append({**rec, "severity": "medium"})
        else:
            matches.append(rec)

    # Trust score: ratio of matches over (matches+issues)
    total = len(matches) + len(issues)
    trust = 100 if total == 0 else round(100 * len(matches) / total)

    return {
        "city": city,
        "trust_score": trust,
        "matches": matches,
        "issues": issues,
    }


def main() -> int:
    pavlov = load("pavlov-scan.json")
    forecast = load("forecast-check.json")
    kalshi = load("kalshi-prices.json")
    if not pavlov or not forecast or not kalshi:
        print("[skip] missing one of: pavlov-scan / forecast-check / kalshi-prices")
        return 0

    cards = pavlov.get("position_cards") or []
    out = {
        "captured_at": datetime.now().isoformat(timespec="seconds"),
        "by_city": {},
        "summary": {
            "cities_checked": 0,
            "cities_with_issues": 0,
            "high_severity_count": 0,
            "low_trust_cities": [],
        },
    }
    for card in cards:
        result = validate_card(card, forecast, kalshi)
        city = result["city"]
        if not city:
            continue
        out["by_city"][city] = result
        out["summary"]["cities_checked"] += 1
        if result["issues"]:
            out["summary"]["cities_with_issues"] += 1
            out["summary"]["high_severity_count"] += sum(
                1 for i in result["issues"] if i.get("severity") == "high"
            )
        if result["trust_score"] < 70:
            out["summary"]["low_trust_cities"].append(city)

    out_path = today_dir() / "pavlov-validation.json"
    out_path.write_text(json.dumps(out, indent=2), encoding="utf-8")
    s = out["summary"]
    print(
        f"[ok] {out_path}\n"
        f"     {s['cities_checked']} cities checked, "
        f"{s['cities_with_issues']} with issues, "
        f"{s['high_severity_count']} high-severity, "
        f"low-trust: {s['low_trust_cities'] or 'none'}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
