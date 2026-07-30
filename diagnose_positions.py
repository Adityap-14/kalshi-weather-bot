"""Show all live signals for today's matrix ENTER positions: PDF box, every
Kalshi B-market in that city, latest forecast, peak so far. Use to spot
mismatches between matrix and market."""

import json
from pathlib import Path
from datetime import date

ROOT = Path(r"C:\Reports\PurpleSalmon") / date.today().isoformat()


def load(name):
    p = ROOT / name
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def main():
    decisions = load("decisions.json")
    kalshi = load("kalshi-prices.json")
    forecast = load("forecast-check.json")
    if not decisions or not kalshi:
        print("missing data"); return

    for p in decisions["positions"]:
        city = p["city"]
        bf, bc = p.get("box_floor_f"), p.get("box_ceiling_f")
        print(f"\n=== {city} · {p['action']} · matrix score {p.get('score'):.0f} ===")
        print(f"  PDF box: {bf}-{bc}F")
        # Forecast values
        fdata = (forecast or {}).get("cities", {}).get(city) or {}
        peak = (fdata.get("station_obs") or {}).get("peak_so_far_f")
        print(f"  Forecast: NWS={fdata.get('nws_high_f')}F  OM={fdata.get('openmeteo_high_f')}F  peak_so_far={peak}F")
        # Kalshi: all B-markets in this city
        kdata = (kalshi.get("by_city") or {}).get(city) or {}
        boxes = [m for m in kdata.get("markets", []) if m.get("strike_type") == "between"]
        print(f"  Kalshi B-markets ({len(boxes)}):")
        for m in sorted(boxes, key=lambda x: x.get("floor_strike") or 0):
            floor = m.get("floor_strike")
            cap = m.get("cap_strike")
            bid = m.get("yes_bid_cents")
            ask = m.get("yes_ask_cents")
            last = m.get("last_price_cents")
            prev = m.get("previous_day_price_cents")
            vol = m.get("recent_volume")
            in_pdf = "  ← inside PDF box" if (bf is not None and bc is not None and floor is not None and bf <= floor and (cap or floor) <= bc) else ""
            print(f"    {m.get('ticker'):<35} floor={floor} cap={cap} bid={bid:>3}¢ ask={ask:>3}¢ last={last}¢ prev_day={prev}¢ vol24={vol}{in_pdf}")


if __name__ == "__main__":
    main()
