"""
find_late_day_arbs.py

Scans all 20 cities for late-day arbitrage opportunities:
buy markets where Kalshi ask is 80-95¢ AND our 4-source consensus shows the
day's peak is firmly inside that box (peak inside, day cooling).
"""

import json
import sys
from datetime import date, datetime
from pathlib import Path

import requests

REPORTS_ROOT = Path(r"C:\Reports\PurpleSalmon")

CITIES = {
    "Atlanta": "KXHIGHTATL", "Austin": "KXHIGHAUS", "Boston": "KXHIGHTBOS",
    "Chicago": "KXHIGHCHI", "Dallas": "KXHIGHTDAL", "DC": "KXHIGHTDC",
    "Denver": "KXHIGHDEN", "Houston": "KXHIGHTHOU", "Las Vegas": "KXHIGHTLV",
    "LA": "KXHIGHLAX", "Miami": "KXHIGHMIA", "Minneapolis": "KXHIGHTMIN",
    "New Orleans": "KXHIGHTNOLA", "NYC": "KXHIGHNY", "OKC": "KXHIGHTOKC",
    "Philadelphia": "KXHIGHPHIL", "Phoenix": "KXHIGHTPHX", "San Antonio": "KXHIGHTSATX",
    "San Francisco": "KXHIGHTSFO", "Seattle": "KXHIGHTSEA",
}
MONTHS = ["JAN","FEB","MAR","APR","MAY","JUN","JUL","AUG","SEP","OCT","NOV","DEC"]


def event_ticker(series: str, d: date) -> str:
    yy = d.strftime("%y")
    return f"{series}-{yy}{MONTHS[d.month - 1]}{d.day:02d}"


def main():
    today = date.today()
    fc = json.loads((REPORTS_ROOT / today.isoformat() / "forecast-check.json").read_text(encoding="utf-8"))

    print(f"{'City':<14} {'Box':<8} {'Ask':>4} {'Consensus':>9} {'Current':>8} {'Cooling?':<8} VERDICT")
    print("-" * 80)
    candidates = []

    for city, series in CITIES.items():
        ev = event_ticker(series, today)
        try:
            r = requests.get(f"https://api.elections.kalshi.com/v1/events/{ev}", timeout=8)
            if r.status_code != 200:
                continue
            markets = (r.json().get("event") or r.json()).get("markets") or []
        except Exception:
            continue

        v = fc["cities"].get(city, {})
        cons_obj = v.get("consensus_peak_f") or {}
        consensus = cons_obj.get("median_f")
        spread = cons_obj.get("spread_f")
        obs = v.get("station_obs") or {}
        peak = obs.get("peak_so_far_f")
        current = obs.get("temp_f")
        cooling = (peak is not None and current is not None and current < peak - 2)

        if consensus is None:
            continue

        for m in markets:
            if m.get("strike_type") != "between":
                continue
            floor = m.get("floor_strike")
            cap = m.get("cap_strike")
            ask = m.get("yes_ask")
            if floor is None or cap is None or ask is None:
                continue
            # Look for the sweet spot: 80-95¢ ask
            if not (80 <= ask <= 95):
                continue
            # Is our consensus solidly inside this box?
            margin = min(consensus - float(floor), float(cap) - consensus)
            if margin < 0.5:
                continue
            # Bonus if peak agrees and day is cooling
            edge_score = margin + (1 if cooling else 0) + (1 if (spread or 99) <= 1 else 0)
            verdict = "BUY" if edge_score >= 2 else "WATCH"
            box_str = f"{floor:.0f}-{cap:.0f}"
            print(f"{city:<14} {box_str:<8} {ask:>3}¢ {consensus:>8.1f}°F {str(current):>7}°F "
                  f"{'yes' if cooling else 'no':<8} {verdict}")
            if verdict == "BUY":
                candidates.append({
                    "city": city,
                    "ticker": m.get("ticker_name") or m.get("ticker"),
                    "box": box_str,
                    "ask_c": ask,
                    "consensus": consensus,
                    "margin_to_box_edge": round(margin, 1),
                    "cooling": cooling,
                    "expected_profit_c": 100 - ask,
                })

    print(f"\n{len(candidates)} BUY candidates")
    print("\nSuggested orders (would deploy roughly $0.85 + fees per contract):")
    for c in candidates:
        print(f"  {c['city']:<14} {c['ticker']:<32} buy 1 @ {c['ask_c']}¢ → if HIT +{c['expected_profit_c']}¢")


if __name__ == "__main__":
    main()
