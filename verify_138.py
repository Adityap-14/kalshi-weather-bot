"""Verify Maxwell #138 predictions vs live Kalshi + Pavlov + multi-source."""
import json
import sys
from pathlib import Path
from datetime import date

ROOT = Path(r"C:\Reports\PurpleSalmon") / date.today().isoformat()
forecast = json.loads((ROOT / "forecast-check.json").read_text(encoding="utf-8"))
kalshi = json.loads((ROOT / "kalshi-prices.json").read_text(encoding="utf-8"))
pavlov = json.loads((ROOT / "pavlov-scan.json").read_text(encoding="utf-8"))

# Maxwell #138's 10 ENTER positions
PLAN_138 = {
    "San Antonio":  (90, 93),
    "Minneapolis":  (80, 83),
    "Las Vegas":    (91, 94),
    "New Orleans":  (84, 87),
    "Houston":      (86, 89),
    "Atlanta":      (85, 88),
    "Boston":       (75, 78),
    "Austin":       (89, 92),
    "Philadelphia": (82, 85),
    "Phoenix":      (97, 100),
}

print(f"{'City':<14} {'Box':<8} {'NWS':>4} {'METAR':>5} {'OM':>3} {'Kalshi':>6} {'Cons':>5} | {'Pavlov':>7} {'KalshiBest':>15} {'KalshiAsk':>9} | Verdict")
print("-" * 130)

for city, (floor, ceil) in PLAN_138.items():
    v = forecast['cities'].get(city, {})
    nws = (v.get('station_obs') or {}).get('peak_so_far_f')
    metar = (v.get('metar_direct') or {}).get('peak_so_far_f')
    om = v.get('openmeteo_high_f')
    kal_impl = v.get('kalshi_implied_f')
    cons = (v.get('consensus_peak_f') or {}).get('median_f')

    # Pavlov's actual high for this city
    pavlov_actual = None
    for c in pavlov.get('position_cards') or []:
        if c.get('city') == city:
            pavlov_actual = c.get('actual_high_f')
            break

    # Best Kalshi market in Maxwell's box
    cdata = (kalshi.get('by_city') or {}).get(city) or {}
    in_box_markets = []
    for m in cdata.get('markets') or []:
        if m.get('strike_type') != 'between':
            continue
        f = m.get('floor_strike'); c = m.get('cap_strike')
        if f is None or c is None: continue
        if floor <= f and c <= ceil:
            in_box_markets.append(m)
    # Best (most expensive = market thinks most likely)
    if in_box_markets:
        best = max(in_box_markets, key=lambda m: m.get('yes_ask_cents') or 0)
        kalshi_best = best.get('ticker', '')[-10:]
        kalshi_ask = best.get('yes_ask_cents')
    else:
        kalshi_best = '—'
        kalshi_ask = None

    # Verdict: where does consensus + pavlov fall relative to box?
    use_temp = cons or pavlov_actual or kal_impl
    if use_temp is None:
        verdict = "?"
    elif floor <= use_temp <= ceil:
        verdict = "HIT (in box)"
    elif use_temp < floor:
        verdict = f"MISS_UNDER ({use_temp:.0f} < {floor})"
    else:
        verdict = f"MISS_OVER ({use_temp:.0f} > {ceil})"

    line = (f"{city:<14} {floor}-{ceil:<3} {str(nws):>4} {str(metar):>5} {str(om):>3} "
            f"{str(kal_impl):>6} {str(cons):>5} | {str(pavlov_actual):>7} "
            f"{kalshi_best:>15} {str(kalshi_ask):>8}c | {verdict}")
    sys.stdout.buffer.write((line + '\n').encode('utf-8', 'replace'))
