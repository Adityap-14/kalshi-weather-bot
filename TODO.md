# Strategy & Bot To-Do List

_Backlog of changes identified during PDF strategy audit (5/20)._

## Backtester data capture gaps **← USER FLAGGED 5/20**

### [ ] Per-tick `tick.jsonl` snapshot
- **Why:** Currently bot's "what I saw at tick T" is scattered across files. Hard to reconstruct deterministically. Replay is approximate.
- **Schema per tick:**
  ```
  {
    "ts": "...",
    "balance": ...,
    "open_positions": [{ticker, fp, fill, current_bid, current_ask}, ...],
    "consensus_per_city": {city: {nws, om, kalshi, median, spread}},
    "peak_per_city": {city: {peak_so_far, current_temp, trend, hourly_next_6h_max}},
    "decisions_per_city": {city: {action, score, threshold, breakdown}},
    "kalshi_asks_per_ticker": {ticker: {bid, ask, last}},
    "decided_to_enter": [...],
    "decided_to_exit": [...],
    "matrix_penalties_applied": {city: [{name, delta}]}
  }
  ```
- **Effort:** 1 hour to log + 30 min to use in replay
- **Value:** Backtester becomes deterministic — given identical tick.jsonl, replay produces identical output. Foundation for rigorous param tuning.
- **File:** `pipeline.py` writes per tick

### [ ] Structured `maxwell-overrides.jsonl`
- **Why:** Mid-day Slack overrides currently raw text only. Backtester can't replay them.
- **Schema:** `{ts, type: PAUSE|EXIT|RESCAN|SIZE_DOWN, affected_cities, raw_excerpt}`
- **Effort:** 30 min
- **Source:** Append from `maxwell_updates.py` when LLM detects override

### [ ] Pavlov scan history
- **Issue:** `pavlov-scan.txt` overwritten each tick. Lost when scrape fails.
- **Fix:** Append to `pavlov-history.jsonl` instead of overwriting. Track per-tick V12 confidence changes for each city.
- **Effort:** 15 min

### [ ] NWS hourly forecast full-array history
- **Currently:** Capture only `next_6h_max`. Lose full hourly array.
- **Fix:** Save full `temps_next_6h: [hr1, hr2, ...]` to history file.
- **Use:** Trajectory analysis (e.g., "warm-up rate per city" patterns).

### [ ] Matrix penalty breakdown per-tick
- **Currently:** decisions snapshots show final score + breakdown for that snapshot only.
- **Fix:** Capture how each penalty fired AT EACH TICK so we can see when forecast drift triggered.
- **Source:** decision_matrix's `breakdown` field — currently only in decisions.json. Should also stream to a `matrix-trace.jsonl`.

---

## To investigate (5/20 backtest sweep findings)

### [ ] Re-score historical decisions with current matrix
- **Issue:** Historical `decisions/*.json` snapshots reflect matrix at THAT time (with old bugs). Replay using them underestimates current bot performance.
- **Fix:** Re-run `decision_agent.py` on past PDFs with current matrix → write `decisions-rescored-YYYYMMDD.json` per day. Backtester uses these instead.
- **Effort:** 2 hours (decision_agent already has PDF parsing; need batch wrapper)
- **Priority:** Critical for backtester to be trustworthy

### [ ] Confirmed: very-loose stop (30%) outperformed 50% on 5/19
- N=1 day caveat. Need more samples.
- Suggests: weather markets dip and recover — tight stops kill winners
- Don't ship without 5+ days of valid backtest data

### [ ] Confirmed: anchor EV ≥40 outperformed ≥30 on 5/19
- N=1 day. But intuitive — 30-40¢ EV picks are marginal
- Worth A/B testing once historical re-score works

---

## Bugs found during 5/25 Austin post-mortem **← 3 verified, unfixed**

_Context: 5/25 Austin lost −$2.18. High settled 89–90°F (B89.5 won). Bot owned
B89.5 but the fast hard-stop sold it at 12:21 (pre-peak) for −$0.99. A time-gate
fix was built and **reverted** — backtest didn't support it (floor net +$0.76
across 5/20–5/25; 5/23 was a counter-case). These three are independent of the
stop and were verified from the logs/exchange._

### [ ] Leg-selection boundary-rounding bug (bought the losing wing)
- **Issue:** `_find_containing(probe)` in `live_trader.py:326` returns the first leg where `floor <= probe <= cap` — **inclusive on both ends**. A probe at an integer boundary (e.g. 88.0) matches both B87.5 (87–88) and B88.5 (88–89) and returns the lower one. The consensus median sat at 88.0 much of 5/25, so it kept grabbing the 87–88 wing.
- **Evidence:** `BOX_SELECTED` log 5/25 flip-flopped B87.5↔B89.5 all day; B88.5 selected **0 times**. Bot held both wings (87–88 + 89–90), straddling the winning 88–89… on 5/25 the high actually hit 89–90 so B89.5 won, but the boundary bug still made it buy the doomed B87.5 (−$1.19 drag).
- **Fix:** half-open bounds (`floor <= probe < cap`) or snap probe to nearest bucket center. Also add "don't buy a leg that straddles a gap from one we already hold."
- **Files:** `live_trader.py` `_find_containing` (~326) + secondary-leg logic (~493–510)
- **Priority:** MEDIUM — costs money on near-integer-forecast days

### [ ] decision_agent peak-temp feed disagrees with forecast_check by ~17°F
- **Issue:** 5/25 17:38 `decisions.md` claimed Austin "peak_so_far 72°F … won't reach 87°F" and HARD_BLOCKed it, while `forecast-check.json` at 17:37 showed peak **88–90°F** (consensus 89.5, station peak 90, METAR 88). The two observed-peak sources are ~17°F apart.
- **Impact on 5/25:** cosmetic (block came at 17:38, after exits) — but the temp feed into `decision_agent` is clearly broken/stale and will mis-score entries on other days.
- **Fix:** reconcile the peak source `decision_agent` uses against `forecast_check.station_obs.peak_so_far_f`; prefer the same feed or flag when they diverge >Δ°F.
- **Files:** `decision_agent.py` (peak/`actual_high` derivation) vs `forecast_check.py`
- **Priority:** MEDIUM — silent wrong-scoring risk

### [ ] daily-attribution reports P&L $0.00 vs real −$2.30
- **Issue:** 5/25 `daily-attribution.md` showed "P&L $+0.00" while Kalshi realized **−$2.30** (Austin −$2.18, Chicago −$0.12) and balance dropped $8.63→$6.04. The attribution calc isn't capturing realized sell losses.
- **Fix:** source realized P&L from Kalshi `get_fills`/`get_positions` `realized_pnl_dollars` rather than whatever it currently sums.
- **Files:** `daily_attribution.py`
- **Priority:** LOW (reporting only) but erodes trust in the daily report

### [ ] EV-anchor formula `ev = v7 − ask` is dimensionally broken
- **Issue:** `live_trader.py:372` computes `ev_cents = v7 - market_ask` and treats `ev >= 30` as an anchor that **bypasses matrix WATCH/SKIP downgrades AND soft drift gates**. But `v7` is confidence the high lands in **Maxwell's whole box** while `market_ask` is the price of a **single 1°-wide leg** — apples to oranges. A cheap leg of even a low-confidence pick reads as a big "EV," so the leg-selection bug (buying cheap wrong legs) directly **inflates the apparent anchor edge** and can override a downgrade into exactly the wrong bucket.
- **Evidence (5/24):** dead Austin leg at `ask=1¢` computed `ev=97` ("massive anchor") — only the `ask < 15¢` dead-market gate stopped it from buying a resolved-NO market. A *live-but-cheap* wrong leg has no such backstop.
- **Fix options:** value the leg against the *leg's* win probability, not box-wide `v7`; or require the anchor leg to be the box-method-selected leg (not just cheapest); or scale EV by `leg_width / box_width`. At minimum, don't let anchor EV override a matrix downgrade on a leg whose ask is in the bottom of the box.
- **Files:** `live_trader.py` (~369–391 anchor block; interacts with `_find_containing` ~326)
- **Priority:** MEDIUM — compounds the leg-selection bug; both feed bad cheap-leg entries
- **Note:** secondary to the dominant issue — **PC uptime during the 5am–6pm trading window** (5/24 lost outright because the machine was off all morning; first pipeline run 12:22pm, first trade 16:56pm after picks had resolved). Fix uptime first, then leg-selection, then this.

---

## Backtester (replay.py) fidelity — partial **← 5/25**

_Replay was made config + leg-selection faithful 5/25 (imports live constants/flags as single source of truth; matrix-flip & trailing OFF by default; leg-selection mirrors live's `_find_containing` priority; per-tick `decisions/decisions-HHMM.json` snapshots). **Trust RELATIVE A/B comparisons and leg-CHOICE validation; absolute P&L is NOT yet trustworthy** until the gaps below close (e.g. 5/25 Chicago replays −$2.76 vs live −$0.12)._

### [ ] Model Maxwell playbook exits in replay
- **Issue:** replay has no equivalent of `_check_playbook_exit`. Live sold Chicago B84.5 at 6:17 on 5/25 via Maxwell's hourly rules; replay held it to a 13:36 hard-stop → wrong P&L and wrong subsequent state.
- **Files:** `replay.py` `try_exits` (port `_check_playbook_exit` from `live_trader.py`)
- **Priority:** MEDIUM — needed for trustworthy absolute P&L

### [ ] Add re-entry guard to replay
- **Issue:** live won't re-buy a city it already traded/exited today (exit-lock + `already_traded_today` semantics + per-city completeness). Replay re-entered Chicago B82.5 on 5/25 (−$1.74) after exiting B84.5; live placed only ONE Chicago order all day.
- **Files:** `replay.py` `try_entries`
- **Priority:** MEDIUM — paired with playbook-exit gap, this is the main absolute-P&L distortion

### [ ] (Inherent) fast-poller granularity
- `tick-history.jsonl` / `kalshi-history.jsonl` are ~12-min pipeline cadence; the 2-min fast-stop logs only when it fires, with no price tape. Replay's hard stops land ~20-30 min late (5/25 B89.5 12:48 vs live 12:21). Only fixable by making `fast_stop_check` log a bid/ask series (a data-capture change).

### [ ] (Inherent) downtime blindness
- Replay assumes the bot ran all day. On PC-off days it shows the counterfactual, not actual: 5/24 replays **+$4.15** (what uptime would've earned) vs actual **−$1.30**. Useful for quantifying uptime cost; not a fidelity bug to "fix."

---

## ✅ Critical playbook parser bug — FIXED 5/25

- ✅ **Maxwell playbook condition parser was firing on unparsed conditions** — "Anytime KORD exceeds 85F → SELL" matched no regex, defaulted to `condition_met=True`, fired exit at 6:17 AM (Chicago temp 55°F, nowhere near 85°F). Cost: −$0.12 on Chicago today.
- ✅ **Fix:** safe default `condition_met=False` (must explicitly verify). Added "exceeds/above/over" → ≥ and "below/under" → ≤ keyword parsing. Verified: peak=55 no fire, peak=87 fires correctly.

## ✅ Critical extraction bug — FIXED 5/24

- ✅ **LLM extraction completeness validation** — decision_agent now scans PDF for expected pick count ("FOUR POSITIONS", "Box X°-Y°" mentions), validates against LLM output, retries up to 2x with hint, caches with status flag. Verified: 5/23 PDF detects 4 expected positions correctly. Tested 5/24 PDF detects 7.

### [ ] OLD: LLM extracted only 1 of 4 picks on 5/23 — left $3-5 on table (resolved by above)
- **Evidence:** PDF says "FOUR POSITIONS IN PAVLOV. ZERO BLOCKED. TWO FLAGGED, TWO CLEAN." Bot extracted only Seattle.
- **Maxwell published:** Seattle 70-73 + Minneapolis 68-71 + Chicago 67-70 + Boston 61-64
- **Bot's decisions.json had:** Seattle only
- **Actual outcomes:** Chicago 69-70 HIT, Boston 61-62 HIT, Seattle MISS → bot missed +$3-5 of likely wins
- **Root cause hypothesis:**
  1. LLM provider returned incomplete structured output
  2. PDF caching locked buggy extraction for entire day (re-runs hit cache)
  3. No validation that extraction count matches PDF's claimed pick count
- **Fix priorities:**
  1. **Extraction completeness validation** — scan PDF text for "FOUR POSITIONS" / "FIVE POSITIONS" / "Box X°-Y°" mentions, count them, fail extraction if structured output has fewer
  2. **Force LLM retry** if mismatch detected (max 3 retries)
  3. **Cache invalidation** if extraction failed validation — don't cache bad output
  4. **Alert on mismatch** — log to daily-attribution as HIGH severity
- **Files to change:** `decision_agent.py` — add `validate_extraction_completeness()` before caching
- **Effort:** 1.5 hours
- **Priority:** **HIGH** — directly costs us money on multi-pick days

---

## 📚 Data backfill (5/24)

### [ ] Pull all 147 of Maxwell's historical PDFs
- **Currently have:** 20 PDFs (~5-6 weeks)
- **Available:** 147 PDFs (full Maxwell archive)
- **Cost:** ~$7 LLM extraction + 250MB storage + 3-4h compute
- **Benefit:** N=500+ settled picks vs N=30 currently. Real statistical confidence on:
  - Maxwell tier hit rates (FRAGILE actually 97%? Or 80%?)
  - Per-city accuracy (Austin 12-streak vs Atlanta A6 pattern)
  - Pattern hit rates (PFL, Desert Clock, Maritime Furnace)
  - Backtest stop tuning at meaningful N
  - Protocol evolution (V5 → V12)
- **Trigger to ship:**
  - When balance ≥ $20 and considering pair-buying (need ROI validation)
  - When considering stop % change (need N > 30 days)
  - When seeing surprising loss patterns (need bigger comparison set)
- **NOT urgent:** bot works fine on current data; no specific question this answers RIGHT NOW

---

## ⏳ Revisit with data (5/22)

### [ ] Drop matrix_flip stop (50% false-positive rate)
- **Data:** historical 2 of 4 matrix-flip stops killed winners ($-4.90 Austin 5/16, others). Net drag on EV.
- **Decision after:** 30+ matrix-flip events logged with stop_effect categorization.
- **Action when triggered:** delete Reason 1 from `check_exits` OR gate it (only fire if Maxwell playbook also says EXIT).

### [ ] Drop or loosen trailing_stop further
- **Data so far:** killed Minneapolis 5/21 winner. Loosened 5/21 night (25¢ gap + 10¢ min profit + 45% pct).
- **Decision after:** 14 days of new params or 5+ trail fires.
- **Action when triggered:** if trail still kills 2+ winners per 10 fires, disable entirely.

### [ ] Drop peak_breach stop (Maxwell's playbook handles it)
- **Theory:** Maxwell publishes hourly exit rules that cover peak-breach scenarios.
- **Data:** 2 of 2 historical peak-breach stops were PROTECTIVE. Real signal.
- **Decision after:** observe whether Maxwell's playbook auto-exec catches the same exits peak-breach catches.
- **Action when triggered:** delete Reason 2 IF playbook proves sufficient. Otherwise keep.

### [ ] Pure Maxwell exit mode (drop matrix_flip + peak_breach + trailing, keep hard_stop + TP + playbook)
- **Math:** EV +$0.20/pick higher than current (at our scale, no stop drag)
- **Risk:** slow-bleed losses possible if Maxwell pick degrades without his playbook signaling
- **Decision after:** 14+ days of clean data, ≥30 settled picks
- **Trigger:** if stop drag (winners killed) > stop saves (losers protected), ship Maxwell mode.

### [ ] Pair buying (both legs of Maxwell's box)
- **Math:** backtest +$2.63 over 8 picks
- **Blocker:** $2 per-position cap. 5 picks × $2 pair = $10 deployed, we have $6.30.
- **Trigger:** balance ≥ $20. Then pair-buy when both legs fit under $2 cap, single-leg otherwise.

### [ ] Tighter hard stop (30% vs 50%)
- **Data:** backtest sweep showed 30% wins by +$1.79 over 4 days
- **Caveat:** N=4 days, no Maxwell-disaster day in sample
- **Decision after:** 14+ days with at least one 3/6 Maxwell day in sample.
- **Action when triggered:** change `HARD_PRICE_FLOOR_PCT` 0.50 → 0.30.

### [ ] Anchor EV threshold raise (30¢ → 40¢)
- **Data:** backtest sweep showed 40¢ outperforms 30¢ on 5/19
- **Caveat:** single day
- **Decision after:** 20+ anchor overrides logged.

---

## ✅ Shipped 5/20

- ✅ Pavlov scraper: 30s timeout + 4 selector fallbacks + networkidle wait
- ✅ EXCELLENT tier with 88% threshold added to matrix
- ✅ KOKC −5% standing correction
- ✅ `pick-outcomes.jsonl` ledger + pipeline wiring (8 historical rows backfilled)
- ✅ Strategy attribution tags (`matrix_enter` / `anchor_override` / `arb`)
- ✅ **Day-replay backtester** (`replay.py`) — A/B test param changes on historical days
- ✅ **CRITICAL FIX: Kill switch no longer blocks check_exits** — was the root cause of Minneapolis getting stranded today. Now kill blocks only new entries; exits + stale-cancels still run.
- ✅ Pavlov scan history (append to `pavlov-history.jsonl`)
- ✅ Enriched forecast history with full hourly array + all sources (NWS/OM/Kalshi/METAR + consensus + spread)
- ✅ Structured `maxwell-overrides.jsonl` (one row per override for backtest replay)
- ✅ Per-tick `tick-history.jsonl` deterministic snapshot — captures balance, open positions, decisions, consensus, obs, hourly, overrides per pipeline tick
- ✅ **Historical decisions re-scored** with current matrix (`rescore_history.py` → `decisions-rescored.json` per day). Replay.py now uses rescored when available.
- ✅ **Backtester unlocked** — N=4 days of valid backtest data now. Param sweep shows real signals.
- ✅ **Fast-stop poller** (`fast_stop_check.py`) — runs every 2 min via Windows scheduled task. Catches price crashes between main pipeline ticks (Minneapolis-style scenario). Hard stop + take-profit only, skips duplicates.
- ✅ **Stop effectiveness tracking** — pick-outcomes now categorizes stops as PROTECTIVE / LATE / UNNECESSARY / NONE with `stop_saved_dollars` signed metric. Reveals: matrix_flip stops have 50% false-positive rate (2/4 sold winners), peak_breach is 100% protective.
- ✅ **CRITICAL FIX: BOX_MISMATCH protection** — diagnosed root cause of matrix_flip false-positives. decision_agent's LLM re-extracts Maxwell's box differently per tick (90-93 → 90-92 → 90-91). When matrix box doesn't cover our held ticker's box, matrix-flip and peak-breach exits are SKIPPED. Austin 5/16 B91.5 −$4.90 disaster would have been avoided. Hard stop / take-profit / trailing stop still fire (price-based, independent of box).
- ✅ **Kill-switch worst-case overhauled** — was using cost basis (treats user's 99¢ terminal hedge as $7 crash risk). Now uses current bid AND adds settlement-imminence guards (≥95¢ = essentially settled YES, no risk; ≤5¢ = settled NO, value already at floor). Today's kill fired falsely at worst=$-7.23; new calc = $-0.20 (no false kill).
- ✅ **Box-pair counterfactual logging** — pick-outcomes.jsonl now includes `pair_pl_estimate` and `pair_vs_single_delta`. Reveals: pair-buying would have saved +$2.63 over 8 historical picks (single P&L −$1.85 → pair estimate +$0.78). Driven by cases where bot picked wrong leg of correct box.
- ✅ **Arb window timezone fix** — was 14-17 PDT (17-20 ET, eastern already settled). Now 11-17 PDT covers all US city peaks. Eastern catches earliest in their afternoon, Pacific catches late afternoon. `locked_in_detector` still gates per-city peak math.
- ✅ **Decision-agent failure fallback** — was `return 2` on LLM timeout (killed entire pipeline → no stops, no exits). Now falls back to existing decisions.json if available, logs WARN, continues with paper/live/late_day/dashboard. Hash unchanged so next tick re-attempts LLM. Saves open positions from being stranded.
- ✅ **PDF extraction caching** — was re-running LLM every tick (50× per day) producing inconsistent box interpretations. Now extraction is cached by PDF content hash. Box locked per day → eliminates drift at source (BOX_MISMATCH protection becomes belt-and-suspenders, no longer the primary defense). Tokens saved ~90%, pipeline 30-60s faster per tick.
- ✅ **Pavlov V12 vs PDF V7 reconciliation** — bot now uses `min(pdf_v7, pavlov_v12)` as effective confidence. If Pavlov mid-day rescan drops V12 below morning PDF, matrix uses the degraded value → could flip ENTER to WATCH/SKIP. Captures real-time signal degradation that PDF-only logic misses.
- ✅ **Rolling 7-day drawdown halt** — `kill_switch_active` now also checks cumulative P&L from `pick-outcomes.jsonl` over last 7 days. If ≤ −$15, activates partial kill (blocks entries, exits still run). Prevents bad-week death spirals. Current rolling P&L: +$1.33 (far from cap).
- ✅ **Pre-deposit soak period** (`balance_tracker.py`) — detects deposit (positive balance jump >$5 not explained by realized P&L), writes `.deposit-soak` marker for 24h. live_trader caps per-position sizing at $1 (half normal) during soak. Validates bot state with smaller bets before deploying fresh capital.
- ✅ **LLM performance tracking** — `llm_client.py` now logs every call/attempt to `llm-performance.jsonl` with provider, model, success, latency, tokens, error. Reveals reliability + cost + speed per provider over time. After 14+ days will inform fallback chain reordering.
- ✅ **Execution drag report v1** (`execution_drag_report.py`) — compares paper book P&L to real. Shows headline drag but flags major caveats: paper uses different sizing scale ($1000 hypothetical book), kill-switch days create false drag, matrix differences. Needs normalization for real attribution. Current "drag" $23 cumulative is misleading.
- ✅ **Locked_in detector audit + tightening** (`locked_in_audit.py`) — found 28% false-positive rate on YES locks (7 of 25). At 90¢ entry = −$0.18 EV/contract (LOSING). Tightened: `FORECAST_BUFFER_F` 2→4, added `LOCKED_YES_INSIDE_BOX_BUFFER_F=0.5` (peak must be inside box, not at edge). Critical fix before balance grows to $50+ when arb mode activates.
- ✅ **Per-city sizing validation** — decision_agent now sets `sizing_warning` field per pick if LLM-extracted size deviates from Maxwell's tier rules (FRAGILE 1%, ACCEPTABLE/GOOD/EXCELLENT 2-3%+1 tolerance). Historical audit: 94% (31/33) match tier rules; 2 legitimate sub-threshold WATCH downgrades. Will catch LLM extraction errors going forward.
- ✅ **Correlation detector** (`correlation_detector.py`) — writes `correlation-alert.json` per tick flagging when 2+ open positions share systemic risk (same region, multiple OM-below-floor, multiple high source spread). Would have flagged 5/18 ATL+DC double miss upfront. Output ready for sizing logic + dashboard to consume.
- ✅ **Daily attribution report** (`daily_attribution.py`) — one-page per-day summary combining P&L by strategy + stop effectiveness + correlation alerts + balance changes + LLM stats + pipeline failures. Generated each pipeline tick to `daily-attribution.md`. Surfaces today's issues immediately.
- ✅ **Maxwell exit playbook auto-extraction** — decision_agent now captures Maxwell's per-pick hourly EXIT PLAYBOOK as structured array `[{time, condition, action}, ...]`. Displayed in `timeline.md`.
- ✅ **Maxwell exit playbook AUTO-EXECUTION** (Reason 7) — `_check_playbook_exit` evaluates each playbook row: parses time (with TZ → PDT), checks condition (temp range / threshold), fires exit if action contains EXIT/SELL. For today's Minneapolis B66.5: will EXIT if peak in 66-67°F by 12 PM PDT (2 PM CDT). Skips storm conditions (no data).
- ✅ **Trailing stop loosened** (5/21 data-driven) — TRAILING_STOP_PCT 0.30→0.45, TRAILING_GAP_C 15→25, TRAILING_MIN_PROFIT_C 5→10. Minneapolis B66.5 today was killed at 56¢ by old tight trail (peak 74→ floor 59) then settled YES at $1. New logic would have held (floor 49, min profit gate 77 not met). Matches backtest finding that weather markets dip+recover.
- ✅ **Mid-day Maxwell Slack extraction expanded** — maxwell_updates.py now captures CONFIDENCE_UP/DOWN (with new V12 %), TRIGGER_UPDATE, HIT_CONFIRM, MISS_CONFIRM, INFO per-city types, plus PROTOCOL_UPDATE / STRATEGY_NOTE globally, plus informational_observations (storm_alert, cloud_cover, wind_shift, sun_emerge) with affects_cities. All flow to maxwell-overrides.jsonl for backtest replay.

## 🔬 Locked-in audit finding (5/21)

- **Locked-YES accuracy: 72%** (18/25) → arb deployment at 90¢ ask = **negative EV** with old detector
- **Locked-NO accuracy: 90.3%** (93/103) — much better
- Tightened criteria shipped. Need 7+ more days of settlements to re-measure.
- **Arb mode remains dormant** until either balance ≥$50 OR detector reaches ≥90% YES accuracy.
- ✅ **Arb-recycle audit** (`arb_recycle_audit.py`) — confirms arb mode has fired ZERO times in production. 12 historical stops, 0 recycle arbs, 0 routine arbs. Root cause: stops fire morning (outside 14-17 window), locked markets at 99¢ exceed 97¢ cap, routine needs $50 balance.

## 🔬 Arb mode dead code at current scale (5/21)

- 7/12 stops fire 8-10 AM (morning) — outside arb window
- 2/12 stops in arb window
- Locked detector finds 8-18 markets/day but all 99¢ — filtered
- Routine arb threshold: $50 balance (we have $7)
- **Recommendation**: keep arb code (no harm) but don't expect deployment until $50+. Consider raising MAX_ASK_C for locked arbs to capture 96-98¢ near-certain plays (~1-2¢ profit per contract, marginal but cumulative).

## 🔬 Pair-buying finding (5/20)

- **Cumulative: +$2.63 better** with pair vs single across 8 historical picks
- Pair wins when box hits but we pick WRONG leg (consensus prediction off)
- Pair loses when box hits AND we pick correct leg (paid 2x for same payout)
- **At current $7 balance: NOT viable** (2x cost, halves position count)
- **At $50+ balance: STRONGLY worth implementing** — saves ~$0.33 per pick avg

## 🔬 Findings from stop-effect tracker (5/20)

- **Stops cumulative: +$3.18 saved** across 8 historical picks
- **Matrix flip has 50% false-positive rate** — sold 2 winners (Austin 5/16 −$4.90, Houston 5/16 −$0.01)
- **Peak-breach: 100% protective** (Atlanta + DC 5/18 saved $3.52 combined)
- **Hard stop: LATE 1 of 1** (NOLA 5/16 exit at 1¢, recovered $0.01)
- **Austin 5/16 B91.5: −$4.90 single-trade loss** from matrix_flip on a winner — worst trade ever. Investigate matrix flip triggers on positions that actually settle YES.

## 🔬 Backtest findings (N=4 days, 5/17-5/20)

- **30% hard stop outperforms 50%** by +$1.79 cumulative across 4 days
  - Reason: weather markets dip intraday before recovering on winners; 50% catches false exits
- **60% and 40% both hurt** — middle zones produce more false exits
- **Pre-trigger entry doesn't change P&L** at this scale (~$0 effect)
- **Anchor EV threshold changes don't matter** at 30/40 (~$0 effect)

**Action:** Don't change `HARD_PRICE_FLOOR_PCT = 0.50` yet. Wait for 14+ days incl. at least one Maxwell-disaster day before tuning. The signal is real but sample needs catastrophic-day to validate.

---

## Priority 1.5 — Dynamic position sizing **← USER FLAGGED 5/20**

### [ ] Intraday contract adjustment (scale up / scale down)
- **Why:** Currently bot buys X contracts at entry, holds, exits all-or-nothing. No mid-day rebalance based on new info.
- **What it should do:**
  - **Scale UP:** if temp trajectory confirms (peak approaching, sources align tighter mid-day), add 1-2 contracts to existing position at current ask
  - **Scale DOWN:** if conviction wavers (new source divergence, forecast trimmed) but not enough to fully exit, sell 1-2 contracts to lock partial profit/reduce risk
  - **Rebalance:** across multiple open positions when one's EV improves and another's degrades
- **Triggers for adjustment:**
  - Hourly forecast revision (NWS hourly update shows trajectory shifted)
  - Consensus spread narrows (e.g., 5°F → 1°F mid-day) — confidence ↑
  - Consensus spread widens — confidence ↓
  - Maxwell mid-day slack override changes position rating
  - Ask climbs to 70-85¢ (lock partial profit before take-profit threshold)
  - Bid bounces back from dip (re-enter at lower price)
- **Sizing math:**
  - Per-tick recompute desired position size = `Kelly fraction × current conviction × balance / current_ask`
  - If desired > current, scale up; if desired < current × 0.7, scale down
  - Hard cap on adjustments per day to prevent churn (e.g., max 3 size changes per ticker)
- **Required code:**
  - `live_trader.py` — new function `adjust_position_size()` between check_exits and place_one_entry
  - Track per-ticker peak_conviction so we don't over-buy at temp peak
  - Track per-tick adjustment count to prevent fee bleed
- **Files to log:**
  - New event types: `SCALE_UP`, `SCALE_DOWN`, `REBALANCE`
  - Tag each adjustment with reason
- **Effort:** 3-4 hours
- **Risk:** Higher than current strategy — more trades = more fees, more chances to over-react. Backtester can validate.
- **Priority:** High — directly addresses today's Minneapolis "fully invested, stuck at 0¢" scenario where partial scale-down at 30¢ would have saved capital.

---

## Priority 1 — Quick wins (10 min each)

### [ ] Add EXCELLENT tier with 88% threshold
- **Evidence:** 9 PDF occurrences. Maxwell uses EXCELLENT for ≥40¢ margins at 88% threshold.
- **Current state:** `decision_matrix.py` only has GOOD/ACCEPTABLE/FRAGILE. EXCELLENT picks map to GOOD → uses 92% threshold (too strict).
- **Files to change:**
  - `decision_matrix.py` — extend `MarginTier` type + `TIER_THRESHOLDS` dict
  - `decision_agent.py` — update LLM enum to include EXCELLENT
- **Impact:** unblocks EXCELLENT-margin picks Maxwell trades at 88% confidence

### [ ] Add KOKC −5% correction
- **Evidence:** 19 PDF mentions. Standing rule. OKC's NWS forecast historically overshoots.
- **Current state:** Not implemented.
- **Files to change:** `decision_matrix.py` — add city-specific bias adjustment to LiveSignals or as standalone penalty
- **Impact:** OKC picks no longer over-weighted on NWS data

---

## Priority 2 — Medium projects (1-2 hours each)

### [ ] Terminal hedge plays ("X°F or below")
- **Evidence:** Formally introduced 5/19 after 5/18 Boston lesson. Maxwell publishes terminal contracts when OM diverges below box floor.
- **Current state:** decision_agent doesn't extract terminals. Matrix doesn't score them. Bot doesn't trade them.
- **Files to change:**
  - `decision_agent.py` — extend LLM prompt to extract `terminal_hedges` as structured field
  - `live_trader.py` — handle terminal market type (not just "between")
- **Impact:** Recovery on miss-under days (Boston 5/18 hypothetical save)

### [ ] Box pair buying (both legs)
- **Evidence:** Maxwell buys both lower + upper legs of his box. Our bot buys 1 leg matching consensus.
- **Current state:** Single-leg only.
- **Files to change:** `live_trader.py` — `place_one_entry` to buy both legs of pair when cost ≤ available cash
- **Trigger:** balance ≥ $20 (need cash for two contracts)
- **Impact:** Variance reduction. Either leg hitting in box pays $1 vs all-or-nothing single-leg.

### [ ] Sub-threshold WATCH inclusion (verify)
- **Evidence:** 5/20 Houston/Austin example — Maxwell included sub-threshold at 1% sizing.
- **Current state:** Partial — anchor override fires when EV ≥ 30¢. Compound HARD_BLOCK requires penalty ≥5.
- **Verification needed:** Confirm anchor override correctly captures Maxwell's sub-threshold picks on next 3-5 days.

---

## Priority 2.5 — Day-replay backtester **← HIGH VALUE**

### [ ] Build full-day bot replay simulator
- **Why:** Validate parameter changes (stop %, anchor EV threshold, A6 magnitude) on historical days BEFORE shipping. Quantify cost of kill-switch days. Compare alternative strategies side-by-side.
- **Current gap:** `backtest_matrix.py` is matrix-only. `simulate_recent.py` doesn't replay entries/exits/stops. No way to ask "what would current bot have done on Atlanta 5/18?"
- **Required:**
  - Refactor `live_trader.py` exit/entry logic into PURE functions (no network/file side effects)
  - New `replay.py`: takes date + optional param overrides, reads decisions.json + kalshi-history.jsonl + forecast-history.jsonl chronologically, simulates each pipeline tick
  - Output: simulated timeline.md + final P&L per pick + cumulative day P&L
- **Effort:** 3-4 hours
- **Caveat:** Bid/ask history is sparse (per-tick, not per-minute). Backtest will be optimistic vs reality (no slippage). Still useful for relative comparisons.
- **Use cases unlocked:**
  - Counterfactual: 5/19 with kill-switch off → quantify missed P&L
  - Counterfactual: Atlanta 5/18 with current stop logic → would it have saved money?
  - A/B test: 50% vs 55% hard stop across 14 days
  - A/B test: pre-trigger vs trigger-gated entry across 14 days

---

## Priority 3 — Larger projects (half-day to days)

### [ ] Momentum single plays
- **Evidence:** Every PDF publishes momentum singles alongside main picks. Cheap entries (4-35¢) with conditional triggers.
- **Current state:** Not extracted, not traded.
- **Required:**
  - LLM prompt to extract `momentum_singles: [{ticker, trigger, price, target}]`
  - Live trigger evaluation (e.g., "if KAUS ≥75°F by noon")
  - Auto-execute when trigger fires
- **Impact:** Captures big-upside long-shot bets (4¢ → $1 = 25x return)

### [ ] Decision_agent prompt audit
- **Evidence:** LLM only extracts 3-tier margin (GOOD/ACCEPTABLE/FRAGILE), missing EXCELLENT. May miss other structured fields.
- **Action:** Review LLM output schema vs PDF content. Add structured fields for terminals, momentum singles, V12 score, anchor flag, A4/A6 status.

### [ ] Storm-suppression awareness (1-4 PM Texas/Oklahoma)
- **Evidence:** Maxwell's exit playbook says "SELL if storms develop 1-4 PM" for TX/OK cities.
- **Current state:** Bot reacts to price drops only, not storm radar.
- **Required:** External weather radar feed (NWS storm prediction center API?) + matrix penalty when active.

---

## Priority 4 — Speculative / requires data

### [ ] Time-of-day tiered stops
- **Status:** Audited 5/19. Walked back because morning-loose stop made Atlanta 5/18 WORSE in counterfactual.
- **Verdict:** Don't ship without 30+ stopped positions of data.

### [ ] Volatility-adjusted stops
- **Status:** Plausible but no data. Need recent N-tick price std dev as input.
- **Verdict:** Defer until 30+ stops logged for backtest.

### [ ] V12 tier-based stop adjustment
- **Status:** Maxwell's own rule says FRAGILE = "exit at first target." Could tighten our hard stop for FRAGILE picks.
- **Verdict:** Worth doing at $100 deposit. Small EV improvement.

### [ ] Named weather pattern bonuses
- **Evidence:** PFL (135 mentions), Sea Breeze Cap (99), Maritime Furnace (68), Desert Clock (103), 850mb Proxy (44).
- **Required:** Weather feature engineering — derive these conditions from raw NWS data (wind direction, gust speed, sky cover, pressure changes).
- **Verdict:** Skip. Too complex for marginal gain. Maxwell himself identifies these manually.

---

## Priority 5 — Position sizing & risk

### [ ] Scale position sizing at deposits
- **Now ($7):** `PER_POSITION_MAX_DOLLARS = $2` (27% per position — too concentrated)
- **At $50 deposit:** Lower to $1.50 (3% per position — matches Maxwell)
- **At $100 deposit:** Keep $1.50-3 (1.5-3% — full Maxwell)
- **At $250+:** Scale to $5-7 per position

### [ ] Daily kill switch tuning
- **Now:** $5 daily max loss. Triggers at 68% bankroll loss.
- **Issue:** Kill fires too early at small balance — also blocks check_exits which is needed to fire stops.
- **Fix idea:** Kill should block new ENTRIES but allow check_exits to continue.

---

## Tracking / data capture **← USER FLAGGED**

### [ ] `pick-outcomes.jsonl` ledger
- **Why:** One row per pick with full attribution — Maxwell call, matrix call, anchor triggered Y/N, fill, exit, settlement, P&L, counterfactual P&L (hold-to-settle, max-size).
- **Unlocks:** Per-strategy P&L attribution, forecast source accuracy by city, stop effectiveness counterfactual, Maxwell-vs-matrix disagreement analysis, sub-threshold inclusion outcomes.
- **Effort:** ~30 min
- **Trigger:** Runs after settlement (~6 PM local) — combines decisions.json + live-trades.jsonl + Kalshi settlement.

### [ ] Strategy attribution tagging
- **Why:** Currently can't distinguish anchor-override P&L from matrix-ENTER P&L from recycle-mode P&L
- **Implementation:** Add `strategy_tag` field to every ORDER_PLACED / EXIT_PLACED event
- **Tags:** `matrix_enter`, `anchor_override`, `arb_routine`, `arb_recycle`, `manual`

### [ ] Forecast accuracy tracker
- **Why:** Quantify NWS vs OM vs Kalshi-implied vs consensus median per city
- **Implementation:** After settlement, compute |predicted_peak − actual_peak| for each source, append to `forecast-accuracy.jsonl`
- **Use:** Detect when a source has systemic bias (e.g., OM low in cold-advection setups). Could become matrix penalty weight.

### [ ] High-frequency Kalshi price tracker
- **Issue:** Current `kalshi-history.jsonl` only logs per pipeline tick (~12-15 min). Misses fast intraday moves. Bad for backtest accuracy.
- **Fix:** Separate scheduled task — polls Kalshi v1/events every 1-2 min for tracked tickers, appends to `kalshi-price-tick.jsonl`. Lightweight, no LLM, just price snapshots.
- **Required:** Auto-discover tracked tickers from today's decisions.json. Only poll markets we're holding or might trade.
- **Storage:** ~50KB/day per city — manageable.
- **Unlocks:** Accurate replay/backtest, better trailing-stop calibration, real fill-vs-mid spread tracking.
- **Effort:** 1 hour
- **Priority:** Medium — current data sufficient for now, becomes critical when backtester ships (P2.5).

### [ ] Operational health metrics
- Pipeline step latency per step (find slow steps — Pavlov click? LLM?)
- LLM error/retry/fallback rate (which provider used most?)
- Pavlov scraper success rate (already failing — track exact %)
- Kalshi API 429/error count
- Fill quality: limit hit at price vs better vs worse
- File: `health-metrics.jsonl` appended at end of each pipeline tick

### [ ] Strategy validation metrics (post-settlement)
- Stop-loss effectiveness: when stop fired, what was hold-to-settle counterfactual?
- Take-profit slippage: sold at 92¢, settled 100¢ → "left $X on table"
- Anchor override hit rate: of anchor-triggered, % that settled YES
- A6 watch effectiveness: of A6-skipped picks, hit rate?
- Time-from-fill-to-stop (median minutes)

### [ ] Risk exposure metrics (intraday)
- Daily drawdown (max paper P&L below entry intraday)
- Concentration (largest position as % bankroll)
- Days since last stop fire
- Worst-case if all open positions → 0

### [ ] Maxwell/matrix behavioral metrics
- Maxwell vs matrix disagreement rate
- Sub-threshold inclusion outcomes (Maxwell's 1% FRAGILE picks: hit rate?)
- Pre-trigger vs post-trigger entry counterfactual (same picks, different prices — quantify edge)

---

## Operational / monitoring

### [ ] Real-time hedge decision log
- **Status:** Manual hedge buys not currently logged separately.
- **Fix:** Add `manual-decisions.jsonl` for any out-of-band trades.

### [ ] Pavlov scraper reliability **← USER FLAGGED**
- **Issue:** Repeated failures. Today 5/20 09:01 — couldn't click "SCAN LIVE WEATHER" within 10s timeout. Pipeline continued with previous scan (stale data risk).
- **Frequency:** Has failed multiple times historically (5/15, 5/19, 5/20).
- **Root cause:** Playwright timeout=10000ms too short. Pavlov page sometimes slow to render the button.
- **Fix steps:**
  1. Increase click timeout from 10s to 30s on "SCAN LIVE WEATHER" button
  2. Add explicit `wait_for_load_state("networkidle")` before button search
  3. Fallback: try alternate selector (e.g., button by role/aria-label)
  4. Retry once on failure before giving up
  5. If still fails, log a clear "STALE_PAVLOV_DATA" warning that propagates to dashboard
- **File:** `pavlov_scraper.py` — the `page.get_by_text("SCAN LIVE WEATHER").first.click()` line
- **Impact:** Without Pavlov fresh data, decision matrix uses cached scan which may not reflect current consensus. Especially bad mid-day when Maxwell's V12 changes from morning baseline.
- **Severity:** Medium — pipeline continues but data freshness degrades silently.

### [ ] Late-day arb timezone
- **Issue:** Window is 14:00-17:00 LOCAL (bot machine PDT). Eastern cities already locked by then.
- **Fix:** Per-city local time evaluation, OR shift window earlier.

---

## Documentation backlog

### [ ] Update CLAUDE.md with current bot architecture
### [ ] Document the 7+ stop-loss exit reasons in single reference
### [ ] Anchor override decision tree as a diagram
### [ ] Maxwell PDF → matrix mapping doc

---

## Items from conversation not yet captured **← 5/20 audit**

### Stop calibration / behavior

### [ ] Trailing stop parameters never validated
- Currently `TRAIL_GAP_C = 15¢` and `TRAIL_PCT = 0.30` (sell when bid ≤ max(peak−15, peak×0.7))
- Never tested empirically. Could be too tight (sells winners) or too loose (gives back gains)
- Awaiting backtester data to tune

### [ ] Take-profit threshold never validated
- Currently `TAKE_PROFIT_ASK_C = 90¢`
- Captured 1 historical TP fire (Austin 5/16 sold at 95¢, settled at $1 — left 5¢ on table)
- Should TP be 85¢ (safer) or 95¢ (more upside)? No data yet

### [ ] Stop fires too late when bid crashes between ticks
- Minneapolis 5/20 example: stop fired at bid=0¢, but should have fired at bid=26¢ earlier in day
- Pipeline 15-min cadence misses fast moves
- **Real fix:** Faster stop-check poller (already in TODO Tier B)
- **Secondary fix:** Could log when bid PASSED through stop threshold between ticks to quantify cost

### Hedging logic

### [ ] Auto-detect Houston-style terminal hedge opportunities
- 5/20: user manually bought ≤84 terminal at 92¢ which saved $0.52
- Pattern: NWS hourly cap < box floor → terminal ≤ box_floor likely YES
- Bot didn't see/act on this
- Need: scan terminal markets after each forecast update, flag if cost-effective hedge available
- Listed in TODO P3 (terminal plays) but could be lighter-weight: just FLAG don't auto-buy

### [ ] Cost-benefit logging for hedge decisions
- When user (or bot) places a hedge, log expected EV vs realized
- Build dataset: "hedge X at price Y, original position Z, outcome was W"
- Validates whether hedging actually adds value over time

### Forecast trajectory analysis

### [ ] Temp-behind-schedule detection
- At 11 AM if forecast says peak 89°F by 2 PM but temp is only 65°F, trajectory is broken
- Could compute "expected temp at hour H given forecast peak" and compare to actual
- Penalty if behind by 2°F+
- Currently we only use `peak_so_far_f` — doesn't capture warming rate

### [ ] Source accuracy logging per city per pattern
- Already in TODO but worth specifying: track NWS error per (city, weather_pattern) tuple
- Eventually: city-specific source weights in matrix instead of equal weighting

### Sizing / portfolio

### [ ] Multi-day position correlation
- Heat dome / front passage day → many cities miss in same direction
- Currently bot treats each pick independently → can have all-day disaster
- Need: detect when picks share systemic risk → cap total exposure that day

### [ ] Realized vs paper P&L reconciliation
- `paper_watcher.py` runs simulated book
- Compare paper book P&L to real P&L → quantify execution drag (slippage, missed entries)
- Helps decide if paper trading shows opportunities bot is missing

### Operational gaps

### [ ] PDF backup if Slack grabber fails
- Currently Slack is sole PDF source
- If Slack login expires or rate-limits, pipeline can't run
- Backup: Email subscription / RSS / web scrape

### [ ] Kalshi market early-close handling
- Some markets close before normal settlement time
- Bot has no awareness of close time → could try to sell into closed market
- Need: track close_time per market, refuse exits within 5 min of close

### [ ] Pipeline fallback when decision_agent times out
- Happened 5/18 — 10-min LLM timeout
- Current: pipeline continues with previous decisions
- Should: alert + use fallback decision (most recent successful snapshot)

### Tuning revisits

### [ ] A6 magnitude (5 vs 10) revisit at 10+ A6-flagged picks
- Currently shipped -5 for 2 misses, -10 for 3+
- Calibration based on N=1 Atlanta case
- Revisit once we have more A6 fires logged with outcomes

### [ ] Anchor EV threshold (30¢) revisit
- 5/20 backtest hint: EV 40¢ outperformed 30¢ on 5/19
- N=1 day — don't ship change yet
- Revisit at 30+ anchor-fired picks

### [ ] Sub-threshold inclusion: WATCH picks performance
- Earlier audit showed WATCH picks went 9/9 (100%) — but n=9
- If WATCH falls below 70% over next 20 picks, anchor override threshold may need raising

### Maxwell strategy depth

### [ ] Maxwell's per-city sizing recognition
- Maxwell explicitly sizes: Anchor 3%, FRAGILE 1%, ACCEPTABLE 2%, etc.
- Our bot accepts whatever size_dollars decision_agent extracts but doesn't validate
- Sanity-check: decision_agent's extracted size_dollars against Maxwell's tier rules

### [ ] Streak detection for hot cities
- Austin had 12-consecutive-hit streak that ended 5/19
- Could flag "hot streak" cities for slightly looser stops or larger size
- High variance — defer until data

### [ ] Pavlov V12 vs PDF V7 reconciliation
- Sometimes Pavlov shows different V12 than PDF V7 (mid-day updates)
- Bot uses PDF V7 — may miss intraday V12 changes
- Need: prefer Pavlov V12 if more recent than PDF capture time

### Pipeline / pre-pipeline gaps

### [ ] Auto-detect new PDF publish (not just morning poll)
- Maxwell sometimes publishes mid-day updates / revised picks
- Slack grabber runs once at 5 AM — misses anything after
- Fix: cron Slack grabber every 30 min during market hours, detect Issue # change

### [ ] Multi-issue per day support
- If Maxwell publishes 2 PDFs (morning + correction), we keep first only
- Bot doesn't reconcile picks across issues — could trade stale plan
- Fix: rank by Issue # / publish time, use latest

### [ ] LLM provider performance comparison
- Fallback chain: NVIDIA → Groq → OpenAI → Anthropic
- Don't track which provider succeeded, which gave best extraction
- Need: per-call provider + token count + extraction quality (did all picks parse correctly?)

### [ ] Maxwell exit playbook auto-extraction
- Every Maxwell PDF has per-pick "EXIT PLAYBOOK" with time-of-day instructions
- LLM extracts entry_trigger + exit_trigger but loses the rich hourly instructions
- E.g. "1 PM 89-90F EXIT half upper leg, 2 PM EXIT full position"
- Bot doesn't follow this — uses generic 5-reason exit ladder instead
- Could add time-conditional partial exits per pick

### [ ] Storm radar feed for TX/OK storm-suppression
- Maxwell's rule: "SELL if storms develop 1-4 PM" for TX/OK
- Bot has zero storm awareness — only reacts to price drops
- Need: NWS storm prediction center API + matrix penalty when active

### Late-day trader specific

### [ ] Late-day arb recycle mode validation
- Recycle mode fires only after a stop loss — but how often does it actually fire?
- Need: track recycle attempts vs successful redeploys vs net P&L recovered
- If recycle fires <5% of stop events, may not be worth the complexity

### [ ] Locked_in detector criteria audit
- Currently requires: peak in box + peak_past + forecast_max_remaining < ceiling + 1 - FORECAST_BUFFER_F (=2)
- Never validated empirically — does this catch real locked markets?
- Compare locked_in flags to actual settlements: false positive rate? false negatives?

### Dashboard / UX

### [ ] Dashboard mobile-friendly view
- Currently desktop HTML only
- Want phone-friendly status: open positions, today P&L, pipeline health
- Real value if you're not at desk

### [ ] Position-level notifications when temp hits trigger
- "Atlanta hit 83°F at 10 AM — trigger met"
- Lighter than full pipeline alert — just informational
- Useful for manual monitoring decisions

### Maxwell strategy auto-update

### [ ] Auto re-scan strategy-rulebook.md weekly
- Currently `pdf_strategy_extractor.py` runs manually
- Should run weekly to catch new amendments (e.g., A7+ when Maxwell adds them)
- Auto-diff against last week's rulebook — flag new rules

### [ ] Auto-flag matrix gap when new Maxwell rule appears
- E.g., if rulebook shows new amendment "A7" not in `decision_matrix.py`, alert
- Prevents matrix drift from Maxwell's protocol

### Worst-case / risk accounting

### [ ] `market_exposure_dollars` field interpretation
- Kalshi field's behavior unclear — sometimes shows current value, sometimes initial cost
- Today's kill switch said worst_case=$-7.23 but actual exposure was $0.59
- Need: document expected behavior, test with deliberate position
- Probably bug in `todays_pl_full` computation

### [ ] Box pair P&L counterfactual logging
- Bot buys single leg matching consensus
- Log what pair-buy P&L would have been (both legs)
- Quantify cost of single-leg-only strategy

### [ ] "Stop fired but didn't save money" tracking
- Today: Minneapolis stop fired at 1¢ when bid was already 0 — recovered $0.01 vs $0 hold-to-settle
- Track when stop fires too late to actually help
- Categorize stops as: PROTECTIVE (saved money) | LATE (no real save) | UNNECESSARY (would have recovered if held)

---

## Notifications / alerts

### [ ] Slack/SMS alert system
- **Why:** Bot fires a stop or hits kill switch — you'd never know unless you check dashboard
- **Triggers to alert on:**
  - Hard stop fires (any position)
  - Kill switch activates
  - Daily P&L crosses ±$5 threshold
  - Pavlov scraper fails 2+ times in a row
  - LLM provider all-fallbacks failed
  - Kalshi API errors spike (>5 in 10 min)
  - Manual override from Maxwell's Slack
- **Implementation:** Slack webhook + new `notifier.py` module
- **Effort:** 2-3 hours
- **Priority:** High — you can't monitor manually all day

---

## Configuration management

### [ ] Move hardcoded params to `config.yaml`
- **Why:** Tune without code edits. Easier for non-developers.
- **Move:**
  - `PER_POSITION_MAX_DOLLARS`, `DAILY_MAX_LOSS_DOLLARS`
  - `HARD_PRICE_FLOOR_PCT`, `TAKE_PROFIT_ASK_C`, `TRAILING_STOP_PCT`
  - `KALSHI_MIN_ASK_C`, `KALSHI_MAX_ASK_C`
  - Anchor EV threshold (currently 30¢ hardcoded)
  - A6 penalty magnitudes (-5, -10)
  - Tier thresholds (92/95/97 + future 88 EXCELLENT)
  - Late-day arb window hours, balance gates
- **File:** `config.yaml` in repo root, loaded via `pydantic` or `dataclasses`
- **Effort:** 2 hours
- **Priority:** Medium

---

## Failure recovery / resilience

### [ ] Kalshi API outage fallback
- **Issue:** If Kalshi goes down mid-day, bot silently skips. No alert, no retry, no degraded mode.
- **Fix:** Retry with exponential backoff. Alert after 3 consecutive failures. Pause new entries but keep monitoring existing positions.

### [ ] Restart resilience
- **Issue:** If bot crashes mid-tick (e.g., during EXIT_ATTEMPT but before EXIT_PLACED), state is inconsistent. No tested recovery path.
- **Fix:** State reconciliation on startup — check Kalshi positions/orders vs logged events, log any drift.

### [ ] Bot self-diagnosis
- **Trigger:** Auto-flag when:
  - 5+ consecutive Pavlov failures
  - LLM timeout 3x in a row
  - Kalshi 429 spike
  - Pipeline tick takes >5 min
- **Action:** Write `HEALTH-DEGRADED` flag file. Pipeline reads on next tick, alerts user.

---

## Maxwell-specific gaps

### [ ] Slack mid-day override coverage audit
- **Issue:** `maxwell_updates.py` exists but coverage unclear. Maxwell sometimes posts "EXIT NOW" / "PAUSE" / "RESCAN" in Slack — are we catching all variants?
- **Action:** Audit recent Slack history (slack-messages.txt) for override-like phrases that bot didn't act on. Categorize miss types.

### [ ] Session anchor sizing recognition
- **Issue:** Maxwell tags ONE pick per day as "SESSION ANCHOR" (highest EV). Gets biggest size. Our bot treats all picks uniformly.
- **Fix:** Decision_agent prompt addition to extract `is_session_anchor` boolean. Live_trader sizing logic checks flag.

### [ ] Maxwell self-reported P&L vs actual
- **Attempted 5/21:** regex extraction from PDF outcomes tables was fragile (table formatting varies).
- **Need:** LLM-based extraction of "Outcomes for PRIOR day" block from each PDF.
- **Defer until:** decision_agent prompt extended to also capture outcomes claims as structured field.
- **Why:** He reports hypothetical $1k-$10k book P&L. Validate his claims against actual settlements. Sanity check.
- **Action:** Per-day reconciliation: PDF-claimed P&L vs computed-from-settlement P&L.

---

## Tax / accounting

### [ ] Cost basis tracking
- **Why:** Real money trading needs cost basis for tax reporting (1099-B).
- **Action:** Per-ticker cumulative buy cost / sell proceeds / realized P&L. Export year-end CSV.
- **Priority:** Low until trading volume warrants

### [ ] Pre-deposit safety soak period
- **Issue:** When user deposits $100, bot sees increased balance and may immediately deploy `PER_POSITION_MAX × 3 = $6` next tick
- **Fix:** Optional "soak period" — 24h delay before scaling sizing after a deposit
- **Implementation:** Track balance changes in `balance-history.jsonl`. Flag deposits >$10. Cap sizing at pre-deposit level for 24h.

### [ ] Rolling-window drawdown halt
- **Issue:** Daily kill fires at −$5 single day, but no halt for cumulative drawdown over multiple days
- **Fix:** If 7-day rolling P&L ≤ −$15 (or 30% of bankroll), pause trading. Manual re-enable required.

---

## Code quality

### [ ] Unit tests
- **Coverage gap:** Zero pytest coverage. `decision_matrix.score_position` is pure function — should have ≥80% test coverage.
- **First targets:**
  - `decision_matrix.score_position` (all penalty paths, all tier thresholds, hard block conditions)
  - `live_trader.cancel_stale_buys` (both directions)
  - `live_trader.check_exits` (all 6 exit reasons)
- **Effort:** 4-6 hours initial setup + ongoing

### [ ] Documentation drift cleanup
- **Issue:** Some scripts reference V7 protocol but Maxwell is on V12. Stale rule references.
- **Action:** Sweep all `.py` files, update comments to current protocol.

### [ ] Disaster recovery / secrets
- **Issue:** Kalshi RSA private key in plain `kalshi-private.pem`. Env vars in user registry only. No backup.
- **Fix:**
  - Document key rotation procedure
  - Backup env vars + key to encrypted USB or password manager
  - Add `BACKUP.md` with restore steps

---

## Strategic analysis

### [ ] Day-of-week / seasonality analysis
- **Question:** Does Maxwell hit better Tue-Fri vs Mon? May patterns vs July?
- **Action:** After 60+ days of data, segment hit rate by day-of-week, month, weather regime.
- **Priority:** Low until larger sample

### [ ] City-specific edge analysis
- **Question:** Which sources (NWS/OM/Kalshi) have the best edge per city?
- **Action:** Per-city, per-source MAE (mean absolute error) on predicted high vs actual. Use to weight source penalties differently per city.
- **Priority:** Medium when 30+ settlements per city

---

_Maintained: 2026-05-20_
_Next review: when balance reaches $50 OR when 30+ trades logged_
