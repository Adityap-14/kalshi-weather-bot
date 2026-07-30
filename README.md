# Kalshi Weather & Crypto Trading Bot

An autonomous bot trading Kalshi's daily city-temperature markets (and, later, its
5-minute crypto up/down markets), built around a third-party forecaster's daily
picks and a deterministic scoring layer on top.

> Research/personal-finance project. Not financial advice. Runs capped and
> low-risk by design — see **Status** below for why.

## What it does

A scheduled pipeline (`pipeline.py`) runs every 10–15 minutes:

1. Pulls a daily PDF of weather-market picks (a third-party forecaster's report)
   via Slack.
2. An LLM (`decision_agent.py`) extracts the picks, with extraction validation
   and retries on short/garbled output.
3. `decision_matrix.py` scores each pick deterministically (EXCELLENT / GOOD /
   ACCEPTABLE / FRAGILE tiers), applying standing corrections for markets/picks
   with a known miss pattern.
4. `forecast_check.py` cross-checks the pick against independent weather data
   (NWS, Open-Meteo, METAR station observations) before anything trades.
5. `live_trader.py` places capped maker orders and manages exits.

A separate `fast_stop_check.py` polls every 2 minutes independently of the main
pipeline, purely for hard-stop and take-profit — a safety layer that stays
active even if the main pipeline is misbehaving.

The system later grew a second signal stream: a 15-minute BTC/ETH up/down
scanner (`crypto_model.py`, `crypto_pavlov_paper.py`) with its own settlement/fee
audit and a maker-order loop, run alongside the weather strategy.

## Stack

Python throughout. `cryptography` for Kalshi's RSA-PSS request signing,
Playwright for PDF/report scraping, `requests` for NWS/Open-Meteo/METAR/Kalshi
APIs, an LLM provider (Anthropic/OpenAI/Groq/NVIDIA, selectable) for pick
extraction, pandas for backtesting. Deployment: Windows Task Scheduler for the
original single-machine setup, migrated to a Raspberry Pi 5 (systemd timers)
for 24/7 data logging and a capped live maker-order loop.

## Architecture

- `pipeline.py` — orchestrator, ~18 sub-steps per run, with an input-hash gate
  so it doesn't redo work when nothing's changed, and an LLM-provider fallback
  chain.
- `fast_stop_check.py` — standalone 2-minute poller, hard-stop + take-profit
  only, independent of pipeline health.
- `kalshi_auth.py` — RSA-PSS request signing against the Kalshi API.
- Per-day data lands in dated report folders (path configurable via env var,
  not part of this repo); `daily_attribution.py` and `replay.py` handle
  end-of-day P&L breakdown and day-replay backtesting.
- **Infra migration:** data-logging and a capped maker loop were moved from a
  single Windows PC (which had an uptime problem — bad trading days correlated
  with the PC being off during the trading window) to a Raspberry Pi 5 running
  systemd timers. `arm_maker_loop.sh` / `arm_maker_macro_loop.sh` /
  `arm_maker_sig_loop.sh` are the deploy scripts for that — they require
  `PURPLE_PI_HOST` (and optionally `PURPLE_PI_SSH_KEY`) set in your shell
  before running; nothing is hardcoded.
- Dozens of side-investigations live in this repo as standalone scripts —
  cross-venue arbitrage (Kalshi vs. Polymarket), wallet copy-trading,
  calibration/peak-timing edges, sports/TSA/music-chart efficiency tests. Each
  was backtested and killed; the scripts are kept as a record of what was
  tried and ruled out, not as active strategies.

## Status

**No proven statistical edge — run capped and low-risk on purpose.** After
backtesting roughly 20 candidate strategies across both the weather and crypto
markets, none held up to a rigorous out-of-sample test. Rather than force it,
the bot runs with small per-position caps and hard risk limits while data
keeps accruing, and a strategy only gets more capital if it clears an explicit
statistical bar (currently: ~100+ live fills at a positive, multi-sigma edge).
That's a deliberate no-scale decision, not an oversight.

This is a personal project, not a product — the code is published for
portfolio/reference purposes.

## Setup

Requires Python 3.11+, a Kalshi account with API access, and API keys for
whichever LLM provider you configure. Copy `.env.example`-style variables into
your shell/registry (`KALSHI_API_KEY_ID`, `KALSHI_PRIVATE_KEY_PATH`, plus your
LLM provider's key) — nothing is read from a committed file. See
`kalshi_auth.py` and `pipeline.py` for the full list of required environment
variables.
