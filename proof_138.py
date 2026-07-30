"""Raw Kalshi proof of Maxwell's #138 settlements."""
import requests

EVENTS = [
    ('Austin',       'KXHIGHAUS-26MAY16',       'B91-92 (Maxwell upper leg)'),
    ('Houston',      'KXHIGHTHOU-26MAY16',      'B88-89'),
    ('Phoenix',      'KXHIGHTPHX-26MAY16',      'B99-100'),
    ('Minneapolis',  'KXHIGHTMIN-26MAY16',      'B80-81 (Maxwell lower)'),
    ('Atlanta',      'KXHIGHTATL-26MAY16',      'B87-88 (Maxwell upper)'),
    ('New Orleans',  'KXHIGHTNOLA-26MAY16',     'B84-85 (Maxwell lower)'),
    ('Las Vegas',    'KXHIGHTLV-26MAY16',       'B93-94 (Maxwell upper)'),
    ('Philadelphia', 'KXHIGHPHIL-26MAY16',      'B84-85 (Maxwell upper)'),
    ('Boston',       'KXHIGHTBOS-26MAY16',      'B75-78 (Maxwell MISS_OVER)'),
]

print(f"{'City':<14} {'Maxwell claim':<30} {'Kalshi settled YES':<20} {'$':<6} VERIFIED?")
print("-"*90)
for city, ev, label in EVENTS:
    r = requests.get(
        f"https://api.elections.kalshi.com/v1/events/{ev}",
        timeout=10,
    )
    if r.status_code != 200:
        print(f"{city:<14} {label:<30} (HTTP {r.status_code})")
        continue
    ev_obj = r.json().get("event") or r.json()
    markets = ev_obj.get("markets") or []
    winning = None
    for m in markets:
        cc = m.get("settlement_value_centicents")
        if cc is None:
            continue
        if cc >= 9000:  # ~$0.90 or more = settled YES
            winning = m
            break
    if winning:
        floor = winning.get("floor_strike") or winning.get("cap_strike")
        cap = winning.get("cap_strike") or winning.get("floor_strike")
        dollars = (winning.get("settlement_value_centicents") or 0) / 10000
        winner_label = f"B{floor}-{cap}"
        print(f"{city:<14} {label:<30} {winner_label:<20} ${dollars:<5.2f} YES")
    else:
        print(f"{city:<14} {label:<30} (no B-leg settled YES — terminal or wide miss)")
