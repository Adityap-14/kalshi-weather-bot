# Kalshi Bot — Pre-Registered Decision Criteria

**Committed: 2026-05-29.** Written BEFORE the forward data arrives, on purpose.
Do not edit the thresholds after seeing forward results — that defeats the point.
This file supersedes the stale HANDOFF.md / TODO.md for "what are we doing and when do we act."

## Current status
- **No demonstrated edge. $0 at risk. Paper-only.**
- Live trading stays OFF. No deposits, no scaling, no manual "just one trade."
- All audit work to date (see `C:\Reports\PurpleSalmon\*-report.md`, `edge-analysis.md`,
  `confluence-backtest.md`) shows: following direction/market loses; the ONLY candidate
  with a plausible, sound edge is buying a top-of-box bucket **when it is underpriced**.

## PRIMARY candidate under test — `maxwell_fragile`
**The contrarian selection rule.** Of Maxwell's APPROVED picks, take ONLY the ones he
rates **`margin_tier == FRAGILE`** (his least-confident, cheap, model-vs-market-divergent
calls); buy his **primary leg** at the morning market ask; **hold to settle; no stop-loss.**
**SKIP** his EXCELLENT/GOOD picks — those are consensus favorites priced 90¢+ and lost
−32¢ OOS in May. Tracked nightly by `paper_logger.py` (`maxwell_fragile` row) →
`confluence-paper-scoreboard.md`.

Why this and not the obvious filter: his EXCELLENT picks backtested WORST (−32¢ May),
FRAGILE backtested BEST and was the only filter positive in both April-train (+37¢) and
May-test (+24.5¢); confound-checked (still +28.7¢ excluding Phoenix/Vegas; spread over 6
cities; raw cheapness `ask≤40` LOST, so it's the FRAGILE label, not just price).

Seed (in-sample, DOES NOT count toward the decision): N=14, ~75% win, +28.7¢/contract
(ex-desert), via `selection_analysis.py`. **N is tiny — this is a LEAD, not proven.**

### Forward window (maxwell_fragile)
- Counts ONLY FRAGILE picks settled on dates **strictly after 2026-05-29**.
- A pick counts ONLY if the day completed and the pipeline captured its data.
- **Honest pacing:** FRAGILE picks are RARE (~14 in 39 days ≈ one every ~3 days). So
  reaching N≥20 forward takes ~2–3 months. This is a slow test by nature — do not rush it.

### Decision rule (evaluate once N ≥ 20 forward FRAGILE picks)
- **GO** (small live test, 1 contract/pick) — ALL of:
  - net EV ≥ **+10¢/contract**, and
  - win% ≥ **55%**, and
  - still net-positive after dropping the single best city, and
  - spans ≥ 3 distinct calendar weeks.
- **KILL**: net EV ≤ **0** over the window (it was the small-sample mirage).
- **HOLD**: anything between, or N < 20 → keep paper-testing, no money.
- Cross-check: confirm `tier=EXCELLENT` stays ≤ 0 forward (validates the contrarian thesis).

## SECONDARY candidate — `top_box_cheap_rel10`
Buy the top bucket of Maxwell's box at the morning ask **only if** ask ≤ (morning
box-favorite ask − 10¢); hold; TP ~88¢; no stop. Weaker evidence than fragile (the
300-day price-only test showed the upper-tail edge is concentrated/regime-bound). Keep
tracking as a control, but the fragile rule is the real lead.

- **GO**: net EV ≥ +5¢ AND win% ≥ 45% over ≥30 forward picks, positive after dropping
  best day, spans ≥3 weeks. **KILL**: ≤ 0. **HOLD**: otherwise.

## If GO
- Sizing: fractional (¼) Kelly, hard-capped tiny. With a ~+8–27¢/≈40¢ edge the bet is small.
- **Risk caps must be smaller than bankroll** (prior audit flagged caps > bankroll).
- This is a learning exercise, not income: at a small bankroll the dollar upside is minor
  even if the edge is real. Decide if it's worth the operational risk before going live.

## Review cadence
- Check `confluence-paper-scoreboard.md` weekly. Do NOT re-tune the rule mid-test.
- If the data pipeline stops capturing (check scheduled tasks + run logs), fix that FIRST —
  a stalled collector silently starves the whole test.
