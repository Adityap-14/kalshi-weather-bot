import json, sys
sys.stdout.reconfigure(encoding='utf-8')
from collections import Counter
from pathlib import Path

outcomes = [json.loads(l) for l in open(r'C:\Reports\PurpleSalmon\pick-outcomes.jsonl') if l.strip()]
settled = [o for o in outcomes if o.get('settlement_value_cc') is not None]
wins  = [o for o in settled if o['settlement_value_cc'] == 10000]
losses = [o for o in settled if o['settlement_value_cc'] == 0]
print(f"Settled: {len(settled)}  Wins: {len(wins)}  Losses: {len(losses)}")

realized   = sum(o.get('realized_pl') or 0 for o in settled)
hts        = sum(o.get('hold_to_settle_pl') or 0 for o in settled)
alpha_lost = hts - realized
print(f"Realized P&L:        ${realized:.2f}")
print(f"Hold-to-settle P&L:  ${hts:.2f}")
print(f"Alpha lost to exits: ${alpha_lost:.2f}")

stops   = Counter(o.get('stop_type','none') for o in settled)
effects = Counter(o.get('stop_effect','NONE') for o in settled)
print(f"\nStop types:   {dict(stops)}")
print(f"Stop effects: {dict(effects)}")

unnecessary = [o for o in settled if o.get('stop_effect') == 'UNNECESSARY']
u_cost = sum((o.get('hold_to_settle_pl') or 0) - (o.get('realized_pl') or 0) for o in unnecessary)
print(f"\nUnnecessary stops: {len(unnecessary)}  cost: ${u_cost:.2f}")
for o in unnecessary:
    delta = (o.get('hold_to_settle_pl') or 0) - (o.get('realized_pl') or 0)
    print(f"  {o['date']} {o['city']}  fill={o.get('fill_price_c')}c  exit={o.get('exit_price_c')}c  hts={o.get('hold_to_settle_pl')}  cost=${delta:.2f}  reason={o.get('exit_reason','')[:60]}")

late = [o for o in settled if o.get('stop_effect') == 'LATE']
print(f"\nLate stops (useless): {len(late)}")
for o in late:
    print(f"  {o['date']} {o['city']}  fill={o.get('fill_price_c')}c  exit={o.get('exit_price_c')}c  hts={o.get('hold_to_settle_pl')}")

fills = [o.get('fill_price_c') for o in settled if o.get('fill_price_c')]
win_fills  = [o.get('fill_price_c') for o in wins  if o.get('fill_price_c')]
loss_fills = [o.get('fill_price_c') for o in losses if o.get('fill_price_c')]
print(f"\nAvg fill overall: {sum(fills)/len(fills):.1f}c")
if win_fills:  print(f"Avg fill on wins:   {sum(win_fills)/len(win_fills):.1f}c")
if loss_fills: print(f"Avg fill on losses: {sum(loss_fills)/len(loss_fills):.1f}c")

# Per-city breakdown
cities = Counter(o['city'] for o in settled)
print("\nPer-city results:")
for city, _ in cities.most_common():
    c_picks = [o for o in settled if o['city'] == city]
    c_wins  = sum(1 for o in c_picks if o['settlement_value_cc'] == 10000)
    c_pl    = sum(o.get('realized_pl') or 0 for o in c_picks)
    c_hts   = sum(o.get('hold_to_settle_pl') or 0 for o in c_picks)
    print(f"  {city:<15} {c_wins}/{len(c_picks)} wins  realized=${c_pl:.2f}  hts=${c_hts:.2f}")

# Maxwell signal vs matrix action alignment
print("\nMaxwell signal vs matrix alignment:")
matrix_actions = Counter(o.get('matrix_action','?') for o in settled)
print(f"  Matrix actions: {dict(matrix_actions)}")
anchor_overrides = [o for o in settled if o.get('anchor_triggered')]
print(f"  Anchor overrides (matrix ignored Maxwell): {len(anchor_overrides)}")
anchor_wins = sum(1 for o in anchor_overrides if o.get('settlement_value_cc') == 10000)
print(f"  Anchor override win rate: {anchor_wins}/{len(anchor_overrides)}")
