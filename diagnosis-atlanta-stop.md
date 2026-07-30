# Atlanta hard-stop failure — root cause

## Timeline
- 09:40 entry: bought 3 @ 63¢ (anchor play, EV=35¢, V7=98)
- 10:14 exit-attempt: sold-limit **3 @ 52¢** triggered by buggy "peak 81°F broke floor 89°F" exit (same peak-past bug as entry side, fix never reached this branch's `peak <= floor - 1` path)
- 13:31 crash: bid=8 ask=9
- 13:35 / 13:47 / 13:56 / 14:xx / ... pipeline ticks: **no further EXIT_* event for Atlanta**
- settle: position_fp=0, realized=-$1.23 (≈ 1 contract filled at 52¢, other 2 stuck on book at 52¢, expired worthless)

## Why hard-stop never fired

`check_exits` early-continues for Atlanta on every later tick because Kalshi's `get_positions` reports `position_fp = "0.00"` while a resting **sell** is on the book (the 52¢ limit reserves the contracts). Filter at live_trader.py:507 drops the ticker → `live_pos is None` → `continue` at :513 → no EXIT_ATTEMPT, no EXIT_FAILED, no log line.

Even if the filter had passed, `count = int(abs(float(live_pos["position_fp"])))` would be 0 → continue at :633.

## Two compounding bugs

1. **Stale exit-sell never cancelled.** `cancel_stale_buys` only handles `action=="buy"` (live_trader.py:412). No symmetric `cancel_stale_sells`. The 10:14 sell at 52¢ stayed on the book all day while market crashed to 1¢. Hard-stop, peak-breach, trailing-stop, take-profit — every exit reason was rendered inert by the dangling resting sell.

2. **Buggy 10:14 exit fired in the first place.** Re-confirm: at 10:14 `peak_so_far=81`, but at 10:14 the day's actual peak hasn't happened (Atlanta peaks ~14-18:00 UTC). The `peak <= floor - 1` reason 2 should require `peak_past=True`. The code at live_trader.py:548 already added that guard for the FLOOR branch. But the exit log says "peak 81°F broke floor 89°F by ≥1°F" — meaning peak_past was True at 10:14. Likely cause: at that snapshot `next_6h_max <= peak` because NWS hourly was lagging, so peak_past=True triggered. The 1°F threshold for peak_past on `current_t < peak - 2` plus a lagging hourly fcst is too eager in the morning.

## Minimal fix (2 changes)

**A. Cancel stale SELLs symmetrically.** Add to `cancel_stale_buys` or new fn:
- If `action=="sell"` AND `my_limit > current_bid + 5` AND `current_bid <= my_limit - 5` → cancel. On next tick, check_exits re-prices into the new bid (or 1¢ floor).

**B. Tighten peak_past on exit side.** Require either:
- `current_local_hour >= 14` (Atlanta peaks 14-18 local), OR
- `peak >= (matrix.box_floor_f - 1)` (only allow floor-breach exit if peak actually got close to the box).

This prevents 10:14 morning false-trip when NWS hourly is stale.

## Confirmation queries

```python
# Confirm position is settled closed
from kalshi_auth import KalshiClient
c = KalshiClient()
for p in c.get_positions()["market_positions"]:
    if "ATL" in p["ticker"]: print(p)
# {'position_fp': '0.00', 'realized_pnl_dollars': '-1.228800', ...}
```
