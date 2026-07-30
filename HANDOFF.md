# Handoff — Purple Salmon Kalshi Bot

## Project
Autonomous bot following Maxwell Wojcik's "Purple Salmon Report" — daily PDF
weather-market picks on Kalshi. Bot reads his PDF + Pavlov scan + multi-source
forecasts, runs deterministic matrix, places orders, manages exits.

## User context
- **Goal:** $200/week sustainable
- **Bankroll:** $8.22 (started week at $6.30, +$2.40)
- **Realistic at $8:** $3-5/week. Needs $2,500 for $200/week.
- **Style:** Wants action over analysis. Pushes back on hedge-talk. Trust their
  pushback — they catch bullshit. Be terse.

## How bot runs
Windows scheduled tasks (all silent via `run_silent.vbs` wrapper):
- **Slack PDF Grabber** — 5 AM daily, pulls Maxwell PDF
- **Pipeline** — 5 AM start, every 10-15 min via `pipeline.py`, runs 18 sub-steps
- **Fast Stop** — every 2 min, 5 AM-6 PM PDT, hard-stop + take-profit only
- **Nightly Summary** — 22:00

Verify: `Get-ScheduledTask | Where { $_.TaskName -match 'Purple|Slack' }`

## Critical files
| File | Purpose |
|------|---------|
| `pipeline.py` | Orchestrator. 18 sub-steps. Inputs-hash gate, LLM fallback. |
| `decision_agent.py` | Reads PDF + sources, LLM extracts picks, applies matrix. **Has PDF cache + extraction validation.** |
| `decision_matrix.py` | Deterministic scoring. EXCELLENT/GOOD/ACCEPTABLE/FRAGILE tiers. A6 watch. KOKC -5%. |
| `live_trader.py` | Places real orders. 7 exit reasons (matrix_flip + trail SUPPRESSED 5/25). |
| `fast_stop_check.py` | Standalone fast poller. Hard-stop + TP only. |
| `kalshi_auth.py` | RSA-PSS auth to Kalshi. |
| `kalshi_live_prices.py` | Pulls v1/events. CITY_TO_SERIES map. |
| `forecast_check.py` | NWS + OM + METAR + Kalshi-implied cross-check. |
| `pavlov_scraper.py` | Playwright scrape of purplesalmon.xyz. |
| `maxwell_updates.py` | LLM extracts mid-day Slack overrides. |
| `tick_snapshot.py` | Per-tick state capture for backtest. |
| `daily_attribution.py` | End-of-day P&L breakdown report. |
| `replay.py` | Day-replay backtester. |
| `rescore_history.py` | Re-applies current matrix to historical PDFs. |
| `TODO.md` | Backlog (~80 items, organized by priority/data-trigger). |
| `HANDOFF.md` | This file. |

## Data locations
- `C:\Reports\PurpleSalmon\YYYY-MM-DD\` — per-day folder
- `C:\Reports\PurpleSalmon\pick-outcomes.jsonl` — cumulative settled trades
- `C:\Reports\PurpleSalmon\llm-performance.jsonl` — LLM call telemetry
- `C:\Reports\pipeline.log` — operational log

## Current bot configuration (5/25)
```python
# live_trader.py
PER_POSITION_MAX_DOLLARS = 2.0
DAILY_MAX_LOSS_DOLLARS = 5.0
ROLLING_DRAWDOWN_LIMIT_DOLLARS = 15.0  # 7-day cumulative
HARD_PRICE_FLOOR_PCT = 0.50            # always-on
TAKE_PROFIT_ASK_C = 90                 # always-on
KALSHI_MIN_ASK_C = 15
KALSHI_MAX_ASK_C = 95

# MAXWELL-PRIORITY MODE (shipped 5/25)
ENABLE_MATRIX_FLIP_EXIT = False        # was killing 50% of winners
ENABLE_TRAILING_STOP = False           # was killing winners on dips
ENABLE_PEAK_BREACH_EXIT = True         # kept (100% protective historically)

# late_day_trader.py
LATE_WINDOW_HOURS = range(11, 17)      # 11 AM - 5 PM PDT
MIN_BALANCE_FOR_ARBS = 50.00           # dormant at $8
MIN_BALANCE_FOR_RECYCLE = 5.00         # active

# decision_matrix.py
TIER_THRESHOLDS = {"EXCELLENT": 88, "GOOD": 92, "ACCEPTABLE": 95, "FRAGILE": 97}
# A6 recent-miss watch: -5 if 2+ consecutive misses, -10 if 3+
# KOKC: -5 standing correction
```

## What's been shipped (~40 fixes, 5 days)
Critical bug fixes:
- Cancel stale SELLs (Atlanta 5/18 stranded sell)
- peak_past time gate (morning false-trips)
- Stops use bid not ask
- BOX_MISMATCH protection (LLM box drift)
- Pre-trigger entry (catch cheap prices)
- Maxwell exit playbook auto-execution (with safe condition parser as of 5/25)
- Kill switch worst-case uses bid + settlement-imminence
- LLM extraction validation (counts expected picks, retries on short)
- Leg-selection: must be inside Maxwell's box
- Matrix-flip + trail SUPPRESSED (Maxwell-priority mode)

Data capture additions:
- PDF extraction cache
- Per-tick snapshot
- Pavlov V12 reconciliation
- Maxwell mid-day Slack expanded (CONFIDENCE_UP/DOWN, storm alerts)
- Pick-outcomes ledger (with stop_effect + pair counterfactual)
- Correlation alert detector
- Daily attribution report
- Balance history + deposit-soak detection
- LLM provider performance log

## Key invariants
- Each ticker buy is dedup'd via `already_traded_today`
- Each ticker sell skipped if open resting sell exists
- BOX_MISMATCH: matrix exit only if matrix box covers position's ticker leg
- Hard stop ALWAYS active (catastrophic safety)
- Take-profit ALWAYS active (free money)

## Known limitations
- N=11 days of real trading. Statistical confidence low.
- Bankroll-constrained: $2/position × $8 cash = max 3-4 trades/day
- Bot doesn't auto-buy pairs (TODO at $20+)
- Bot doesn't auto-hedge with terminal contracts
- Storm-suppression awareness missing (no radar)

## Maxwell statistics (validated)
- ENTER picks: 73% hit (8/11)
- WATCH picks: 100% hit (7/7, small sample)
- Overall: 83% (19/23 settled across 11 days)
- His variance is bimodal: 8/8 perfect days, 3/6 disaster days

## User's behavioral patterns (observed)
- Asks "ship?" — usually wants ACT-decisively, not hedge
- Pushes back on speculative complexity (rejected tiered stops twice)
- Wants weekly/daily summaries, not philosophical analyses
- Will catch overstated claims — be honest about caveats
- Tendency to want more changes when bot has bad days — resist this if N too small

## TODOs that matter (priority order)
1. **Pair-buying** (TODO P2) — at $20+ balance, +$2.63 over 8 picks
2. **Notifications** — waiting for user channel choice
3. **147 PDF backfill** — when needed for backtest validation
4. **Storm radar feed** — too complex for current value

## What NOT to ship
- More tiered stops (tested, lost $0.56)
- More matrix penalty knobs (50% false positive rate already)
- Reverse-engineer Maxwell's model (months of work, marginal vs trusting him)
- Anything claiming "obvious improvement" without backtest validation

## How to verify everything's working
```bash
# Are tasks running?
Get-ScheduledTask | Where { $_.TaskName -match 'Purple|Slack' } | ForEach-Object {
    $i = Get-ScheduledTaskInfo $_
    "$($_.TaskName) | $($_.State) | last=$($i.LastTaskResult)"
}

# Latest pipeline
tail -10 /c/Reports/pipeline.log

# Today's plan
python -c "import json; d = json.load(open(r'C:\Reports\PurpleSalmon\YYYY-MM-DD\decisions.json')); [print(p['city'], p['action']) for p in d['positions']]"

# Today's trades
python -c "import json; [print(json.loads(l)) for l in open(r'C:\Reports\PurpleSalmon\YYYY-MM-DD\live-trades.jsonl') if 'ORDER_PLACED' in l]"

# Current balance + positions
python -c "from kalshi_auth import KalshiClient; c = KalshiClient(); print(c.get_balance())"
```

## First action if you take over
1. Read this file
2. Check `C:\Reports\PurpleSalmon\TODAY\daily-attribution.md` for current state
3. Check `TODO.md` for top items
4. Don't ship anything until user explicitly asks
5. Be terse. Trust their pushback. Don't propose tiered-anything.

## Last thoughts
Bot is in good shape architecturally. The work left is patience (data) + bankroll
(unlocks pair-buying + late-day arbs). Resist the urge to keep shipping fixes.
Most "obvious improvements" we tested either didn't help (tiered stops) or
introduced bugs (trail tightness, matrix flip). The current setup with
Maxwell-priority mode + hard stop floor is the most defensible bot we've had.

End of handoff.
