"""
maxwell_138_pnl.py

Compute Maxwell's #138 (May 16) hypothetical P/L if traded using REAL morning
Kalshi prices (not end-of-day). For each city, pulls the earliest recorded
ask today from kalshi-history.jsonl for the box leg most likely to hit.
"""

import json
import sys
from pathlib import Path
from datetime import date

ROOT = Path(r"C:\Reports\PurpleSalmon") / date.today().isoformat()

# Maxwell #138 plan: (box_floor, box_ceiling, alloc_pct, v7_pct, tier)
PLAN = [
    ("San Antonio",  90, 93, 3, 89, "EXCELLENT"),
    ("Minneapolis",  80, 83, 3, 98, "EXCELLENT"),
    ("Las Vegas",    91, 94, 2, 98, "ACCEPTABLE"),
    ("New Orleans",  84, 87, 2, 98, "ACCEPTABLE"),
    ("Houston",      86, 89, 2, 98, "ACCEPTABLE"),
    ("Atlanta",      85, 88, 3, 98, "GOOD"),
    ("Boston",       75, 78, 3, 98, "GOOD"),
    ("Austin",       89, 92, 3, 98, "GOOD"),
    ("Philadelphia", 82, 85, 1, 98, "FRAGILE"),
    ("Phoenix",      97, 100, 1, 97, "FRAGILE"),
]

# Live actual highs (we'll use consensus from forecast-check)
fc = json.loads((ROOT / "forecast-check.json").read_text(encoding="utf-8"))
kalshi_now = json.loads((ROOT / "kalshi-prices.json").read_text(encoding="utf-8"))

def consensus_peak(city: str) -> float | None:
    c = (fc.get("cities", {}).get(city) or {})
    return (c.get("consensus_peak_f") or {}).get("median_f")

# Build city → list of (ticker, floor, ceiling, current_ask) for B-markets in Maxwell's box
def in_box_markets(city: str, floor: int, ceil: int) -> list[dict]:
    cdata = (kalshi_now.get("by_city") or {}).get(city) or {}
    out = []
    for m in cdata.get("markets") or []:
        if m.get("strike_type") != "between":
            continue
        f = m.get("floor_strike"); c = m.get("cap_strike")
        if f is None or c is None: continue
        if floor <= f and c <= ceil:
            out.append({
                "ticker": m["ticker"],
                "floor": f,
                "cap": c,
                "current_ask": m.get("yes_ask_cents"),
            })
    return out

# Replay kalshi-history.jsonl per ticker to find earliest morning ask + closing ask
history = ROOT / "kalshi-history.jsonl"
ticker_history: dict[str, list[dict]] = {}
if history.exists():
    for line in history.read_text(encoding="utf-8").splitlines():
        try:
            rec = json.loads(line)
        except Exception:
            continue
        t = rec.get("ticker")
        if not t:
            continue
        ticker_history.setdefault(t, []).append(rec)
for t, recs in ticker_history.items():
    recs.sort(key=lambda r: r.get("ts") or "")

def morning_ask(ticker: str) -> int | None:
    recs = ticker_history.get(ticker) or []
    for r in recs:
        a = r.get("yes_ask_cents")
        if a is not None and a > 0:
            return a
    return None

ACCOUNT = 100.0
total_pnl = 0.0
results = []

print(f"{'City':<14} {'Box':<8} {'Peak':>5} {'Hit?':<8} {'Leg':<22} {'mAsk':>5} {'cAsk':>5} {'Sized':>6} {'#ct':>4} {'P/L':>7}")
print("-" * 100)

for city, floor, ceil, alloc, v7, tier in PLAN:
    peak = consensus_peak(city)
    legs = in_box_markets(city, floor, ceil)

    # If hit, pick the leg the peak lands in. If miss, use the most-expected morning leg (highest morning ask) for sizing reference.
    hit = peak is not None and floor <= peak <= ceil
    target_leg = None
    if hit and peak is not None:
        for L in legs:
            if L["floor"] <= peak <= L["cap"]:
                target_leg = L
                break
        if target_leg is None and legs:
            # closest leg by midpoint
            target_leg = min(legs, key=lambda L: abs(((L["floor"]+L["cap"])/2) - peak))
    elif legs:
        # If miss, pick leg with highest morning ask (what the market thought)
        legs_with_morning = [(L, morning_ask(L["ticker"])) for L in legs]
        legs_with_morning = [(L, a) for L, a in legs_with_morning if a is not None]
        if legs_with_morning:
            target_leg = max(legs_with_morning, key=lambda x: x[1])[0]
        else:
            target_leg = legs[0]

    if not target_leg:
        print(f"{city:<14} {floor}-{ceil:<3}  (no Kalshi market in box)")
        continue

    morning_a = morning_ask(target_leg["ticker"])
    current_a = target_leg["current_ask"]
    sized_dollars = round(alloc / 100.0 * ACCOUNT, 2)

    if morning_a is None or morning_a <= 0:
        print(f"{city:<14} {floor}-{ceil:<3} {peak} no morning data for {target_leg['ticker']}")
        continue

    contracts = int(sized_dollars * 100 / morning_a)
    if contracts <= 0:
        print(f"{city:<14} {floor}-{ceil:<3} sized ${sized_dollars} too small for {morning_a}¢")
        continue

    if hit:
        # Settles at 100¢, profit per contract = 100 - morning_a
        pnl = contracts * (100 - morning_a) / 100.0
    else:
        # Settles at 0¢, full loss
        pnl = -contracts * morning_a / 100.0

    total_pnl += pnl
    hit_str = "HIT" if hit else "MISS"
    leg_str = f"B{target_leg['floor']}-{target_leg['cap']}"
    print(f"{city:<14} {floor}-{ceil:<3} {str(peak):>5} {hit_str:<8} {leg_str:<22} {morning_a:>4}¢ {str(current_a):>5} ${sized_dollars:>5.2f} {contracts:>4} ${pnl:>+6.2f}")

print("-" * 100)
print(f"{'TOTAL':<14} {'':<46} {'':<13} ${total_pnl:>+6.2f}")
