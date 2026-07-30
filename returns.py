"""Quick capital-return rundown since going live."""
from kalshi_auth import KalshiClient
from datetime import datetime

STARTING_DATE = "2026-05-15"
STARTING = 7.65

c = KalshiClient()
bal = c.get_balance()
cur = (bal.get("balance", 0)) / 100.0 if bal else 0.0

# Daily balance estimate via fills (negative cash flow = buys, +ve = settles)
fills = c.get_fills(limit=500)
fills_list = (fills or {}).get("fills") or []

from collections import Counter
day_count = Counter((f.get("created_time") or "")[:10] for f in fills_list)

print(f"\n=== Capital ===")
print(f"  Started ({STARTING_DATE}):  ${STARTING:.2f}")
print(f"  Now:                  ${cur:.2f}")
delta = cur - STARTING
pct = (delta / STARTING) * 100
print(f"  Net change:           ${delta:+.2f}  ({pct:+.1f}%)")

print(f"\n=== Fills per day ===")
for day in sorted(day_count):
    print(f"  {day}: {day_count[day]} fills")

print(f"\n=== Notes ===")
print(f"  Bot went live 5/15. Two silent bugs:")
print(f"    - 5/16: traded yesterday's PDF (fixed)")
print(f"    - 5/17: NameError blocked all entries (fixed)")
print(f"  Net loss from bugs: ~$0.83")
print(f"  No clean test day yet. First clean day will be tomorrow if pipeline fires.")
