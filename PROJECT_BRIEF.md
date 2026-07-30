# Purple Salmon Trading Bot — Project Brief

_As of 2026-05-26. Living document. Replaces ad-hoc context._

---

## 1. What this is

An autonomous Kalshi weather-market trading bot that follows **Maxwell Wojcik's "Purple Salmon Report"** PDF picks. Each morning Maxwell publishes 2–6 trades (specific temperature boxes per city for that day's high). The bot ingests his PDF from Slack, cross-validates with multi-source weather data, scores each pick through a deterministic decision matrix, and places real orders on Kalshi with RSA-PSS signed requests.

**Goal:** $200/week profit. **Started:** $7.65. **Current:** $5.57 (3.98 cash + 1.59 open Austin position).

**Edge thesis:** Maxwell hits ~83% on his published picks (own audit, 138 PDFs). The bot's job is to follow him with discipline — not replicate his system, not outsmart him.

---

## 2. Daily lifecycle

```
~7:00 AM CT   Maxwell posts PDF in Slack
~7:05 AM      slack_pdf_grabber.py pulls PDF (auto, currently brittle — see §7)
~7:10 AM      pipeline.py runs end-to-end:
                ├── pdf_strategy_extractor.py  → boxes + V7 + tier per city
                ├── pavlov_scraper.py          → V12 from Pavlov.cc
                ├── forecast_check.py          → NWS / METAR / Open-Meteo / Kalshi
                ├── decision_agent.py          → reconcile + LLM extract
                ├── decision_matrix.py         → score, apply amendments (A4/A6/A7/A8)
                └── live_trader.py             → place orders if ENTER
8 AM–6 PM CT  Every 5 min (live_trader) + every 2 min (fast_stop_check):
                ├── Recheck prices
                ├── Run 7-trigger exit ladder
                └── Sell on stop/take-profit/playbook/etc.
~6:00 PM      pipeline runs settlement pass, writes pick-outcomes.jsonl
~6:05 PM      daily_attribution.py writes daily-attribution-{date}.md
```

---

## 3. Core components

| File | Role | Status |
|------|------|--------|
| `live_trader.py` | Place orders, 7-trigger exit ladder, risk caps | Production |
| `fast_stop_check.py` | 2-min cadence stop/take-profit during market hours | Production |
| `pipeline.py` | End-to-end orchestration | Production |
| `decision_agent.py` | LLM PDF extract + Pavlov reconcile | Production, LLM-validated |
| `decision_matrix.py` | Deterministic scoring + amendments (A4/A6/A7/A8) | Production |
| `pdf_strategy_extractor.py` | PDF → structured picks | Production |
| `pavlov_scraper.py` | Pavlov.cc V12 scrape | Production |
| `forecast_check.py` | NWS + METAR + Open-Meteo + Kalshi implied | Production |
| `kalshi_auth.py` | RSA-PSS signed HTTP client | Production |
| `daily_attribution.py` | End-of-day P&L attribution | Production |
| `slack_pdf_grabber.py` | Slack web scrape for PDF | **Fragile** — see §7 |
| `replay.py` | Backtester over historical days | Production, used for tuning |

**Reports:** `C:\Reports\PurpleSalmon\{YYYY-MM-DD}\` — per-day decisions, prices, history, settlement, attribution.

---

## 4. Strategy details

### Matrix scoring
Each pick scored against thresholds: `EXCELLENT 88 / GOOD 92 / ACCEPTABLE 95 / FRAGILE 97`.
Score = base V7 × consensus modifiers, then penalties applied:

| Amendment | What it does | Status |
|-----------|--------------|--------|
| **A4** | 3+ AFD signals → −10% score | Shipped |
| **A6** | Recent miss watch (city missed in last 7 days) → −5/−10 | Shipped |
| **A7** | Terminal hedge (NWS forecast BELOW box floor near close) | **Not shipped — caused MIN loss today** |
| **A8** | NO-position hedge when OM above ceiling | Shipped |
| KOKC | −5% standing correction | Shipped |

### Anchor plays
Bypass matrix if `V7 − ask ≥ 30¢` (high EV). Logic ships, occasionally tweaked.

### Maxwell-priority mode
`ENABLE_MATRIX_FLIP_EXIT = False`, `ENABLE_TRAILING_STOP = False`. Bot follows Maxwell's exit logic, not its own matrix flip. Empirically matrix flip was killing 50% winners.

### Exit ladder (7 triggers)
1. Matrix flip _(disabled in Maxwell-priority mode)_
2. Peak breach (intraday peak > box ceiling)
3. Take profit (ask ≥ 95¢)
4. Trailing stop _(disabled in Maxwell-priority mode)_
5. Hard stop (bid ≤ 50% of fill)
6. Arb thesis broken
7. Maxwell playbook exit (hourly time-conditional from PDF)

### Risk caps
- `PER_POSITION_MAX_DOLLARS = 2.00`
- `DAILY_MAX_LOSS_DOLLARS = 5.00`
- `ROLLING_DRAWDOWN_LIMIT_DOLLARS = 15.00`

### Kelly sizing
1/4 Kelly, ~10% of cash per trade, $5 absolute cap.

---

## 5. What's working

- Order placement, fills, position tracking — 100% reliable
- Hard stops fire correctly
- Decision matrix is deterministic and audit-trail logged
- LLM extraction completeness validation (shipped after 5/23 incident)
- BOX_MISMATCH guard prevents wrong-leg exits
- Maxwell playbook parser handles hourly time-conditionals
- Daily attribution doc auto-generated

---

## 6. What's broken / leaking money

| Issue | Last loss attributed | Priority |
|-------|---------------------|----------|
| **No A7 NWS-below-floor guard at entry** | MIN today (−$0.20) | P1 |
| **Slack PDF auto-pull fragile** | Today's morning failure | P1 |
| **Single-leg execution at small bankroll** | ~30% Maxwell-coverage gap | P1 (waits for $25+) |
| **PC sleep kills morning entries** | Intermittent | P2 |
| **No notifications** | Find out hours late | P2 |

---

## 7. Slack PDF auto-pull — the real bug

Currently scrapes Slack via Playwright (`playwright-profile-slack`). Failure mode is **session expiry** + **30s timeout too aggressive**. Once cookies age out, every run fails until manual re-auth.

**Fix tiers (don't ship today, but plan):**
1. Bump timeout + 3× exponential backoff retry → patches symptom
2. **Migrate to Slack official API with bot token** → real fix. `conversations.history` + file URL fetch. Stateless, no session expiry, 99.9% reliable.

Slack scraping is **not deposit-grade** infrastructure. Required before $500+ deposits.

---

## 8. Deposit roadmap → $2k by end of summer

| Tier | Target | Gates to clear |
|------|--------|----------------|
| **$25** | Week 1–2 | 5 trading days unattended, no day worse than −$1, Slack pull stable |
| **$100** | Week 2–3 | 10-day rolling win-rate ≥ 55%, pair-buying verified live, no box-mismatch incidents |
| **$500** | Week 4–6 | 20-day positive P&L, max drawdown ≤ 8%, A7 shipped & observed firing, Slack-API migration done |
| **$2000** | End of summer | 30-day Sharpe > 1, Pi or sleep-disabled PC 24/7, SMS notifications working, UI live |

**No gate skipping.** A bug at $2k = real money.

---

## 9. New initiatives (planned, not yet built)

### 9.1 UI — operator dashboard

**Goal:** Glanceable status without SSH'ing into the Pi or opening 6 jsonl files.

**Stack proposal:**
- **Backend:** FastAPI (Python — same env as bot, zero new deps).
  - Exposes `/api/state` (current positions, balance, today's picks, matrix scores).
  - Exposes `/api/history` (last 30 days P&L, settled outcomes).
  - Exposes `/api/events` (SSE stream tailing `pipeline.log` + key events).
  - Read-only by default. Optional auth-gated POST endpoints for kill-switch / manual sell.
- **Frontend:** Next.js or plain Vite + React. Hosted on Vercel free tier, polls Pi over Tailscale or Cloudflare Tunnel.
  - **Pages:**
    1. **Today** — positions, current bid/ask, P&L live, matrix scores, exit triggers status, manual sell buttons (auth-gated).
    2. **History** — daily attribution cards, settled outcomes, win-rate streaks, balance chart.
    3. **Maxwell vs Bot** — side-by-side: his picks, our actions, outcomes, coverage %.
    4. **Logs** — live tailing of pipeline.log, filterable.
    5. **Config** — current risk caps, toggles. Read-only; edits require redeploy.
- **Auth:** Single-user token in env var. No accounts needed.
- **Effort:** ~8–12h. Most cost in frontend polish. Backend is trivial.

**Why FastAPI + Next.js, not Streamlit/Gradio:**
- Streamlit is fine for prototypes but breaks if you want phone-friendly + real-time + role gating later.
- FastAPI gives a clean API surface the Pi exposes; UI is decoupled and can move (Vercel today, embed in a status page tomorrow).
- Phone usability matters — you'll check this from a phone at the gym.

### 9.2 Raspberry Pi — unattended 24/7

**Why:** Your PC sleeps, sometimes crashes, can't be trusted overnight. Bot must survive without you.

**Hardware:** Raspberry Pi 5 (8GB) + good SD card (256GB Samsung Pro Endurance) + small UPS battery. ~$120 all-in.

**OS:** Raspberry Pi OS 64-bit Lite (no desktop). Headless.

**Stack on Pi:**
- Python 3.12 venv with same requirements.txt
- `systemd` services:
  - `purple-pipeline.service` — runs `pipeline.py` every 5 min via systemd timer
  - `purple-faststop.service` — runs `fast_stop_check.py` every 2 min
  - `purple-attribution.service` — runs `daily_attribution.py` at 6:05 PM
  - `purple-api.service` — runs FastAPI server for UI
- **Tailscale** for remote access (free, no port forwarding, mesh VPN)
- **Logs:** `journalctl` + same `C:\Reports\*` paths mapped to `/var/lib/purple-salmon/`

**Slack pull on Pi:**
- **Must migrate to Slack API** (§7 tier 3) — Pi can't run headed Playwright for re-auth. Bot token only.

**LLM calls on Pi:**
- Already cloud-hosted (NVIDIA / Groq / OpenAI / Anthropic) → no local compute needed. Pi is just orchestrator + HTTP client.

**Effort:** ~6–10h. Breakdown:
- 1h: Pi setup, SSH, Tailscale
- 1h: Python env + repo clone + secrets via env vars
- 2h: systemd unit files + timers + log rotation
- 2h: Slack API migration (blocker for Pi)
- 1h: SMS hookup (see §9.3)
- 1–2h: UI deploy + Tailscale routing
- 1h: Burn-in test (24h watch)

**Failure modes to handle:**
- Power loss → UPS gives 5–10 min for clean shutdown
- SD card corruption → weekly `rsync` backup of `/var/lib/purple-salmon/`
- Network drop → retries already in place, but log + alert via SMS

### 9.3 SMS notifications

**Goal:** Know when bot does something noteworthy — without checking a screen.

**Provider:** **Twilio** (most reliable for transactional SMS). Free trial credit covers months at our volume. ~$0.01/SMS.

**Alternative:** Telegram bot — free, instant, richer formatting. Skip SMS, use Telegram instead unless you specifically need SMS-to-phone reliability for areas with poor data.

**Recommendation:** Telegram first (free, 10 min to set up). SMS later if Telegram falls down or you want belt + suspenders.

**Events to notify:**

| Severity | Event | Channel |
|----------|-------|---------|
| **Critical** | Daily max loss hit, kill switch fired, Slack pull failed | SMS + Telegram |
| **High** | Hard stop fired, take-profit fired, position opened | Telegram |
| **Info** | Settlement summary, daily attribution ready | Telegram |
| **Debug** | LLM fallback, Pavlov scrape retry, fee anomaly | Telegram (verbose channel) |

**Implementation:**
- `notifier.py` — single module, `send(severity, msg)` API
- Twilio / Telegram credentials in `.env`
- Hook into existing `log_event()` calls — filter by event type
- Throttle: max 1 SMS per 5 min for same event class (avoid storms)

**Effort:** 2–4h.

---

## 10. Backlog (not blocking deposits but real)

From `TODO.md`, the items actually worth shipping (not stale):

- [ ] **A7 NWS-below-floor entry guard** (P1, blocks $500 tier)
- [ ] **Slack bot token migration** (P1, blocks Pi + $500 tier)
- [ ] **Pair-buying logic enabled at $25+ bankroll** (P1, blocks $100 tier)
- [ ] **Per-tick `tick.jsonl`** — deterministic replay (P2)
- [ ] **Structured `maxwell-overrides.jsonl`** — Slack overrides captured (P2)
- [ ] **Notifier module** (P2, blocks $2k tier)
- [ ] **UI (FastAPI + Next.js)** (P2)
- [ ] **Pi migration** (P1 for $2k tier)
- [ ] **Pavlov scan history append** — currently overwritten (P3)
- [ ] **NWS full hourly array** — currently 6h-max only (P3)
- [ ] **Matrix penalty trace per-tick** (P3)

**Stale items to delete from TODO.md:** ~80 items already shipped, marked unchecked. Cleanup task itself (~30 min).

---

## 11. Hard rules — what NOT to ship

Drawn from this session's bug history. Future-me / next agent: don't repeat.

1. **No AI council / multi-LLM voting.** Adds cost, latency, failure modes; doesn't fix any actual losing trade. Deterministic matrix IS the council.
2. **No tiered stops.** Tested in backtest, lost $0.56. Hard stop at 50% works; don't add complexity.
3. **No matrix-flip re-enable.** It killed 50% winners. Maxwell-priority mode stays on until proven otherwise on 30+ days.
4. **No PDF backfill of 147 historical PDFs** unless answering a specific question. ~$7 LLM cost, 250MB storage, marginal value.
5. **No reverse-engineering Maxwell's system.** Follow, don't replicate. His edge is human judgment; ours is discipline.
6. **No speculative refactors during losing days.** When bleeding, ship one targeted fix, watch a settlement, decide.

---

## 12. Operational status (today, 2026-05-26)

- **Balance:** $5.57 ($3.98 cash + $1.59 portfolio)
- **Open:** KXHIGHAUS-26MAY26-B89.5 × 3 @ 57¢ fill, bid 53¢
- **Closed today:** KXHIGHTMIN-26MAY26-B89.5 × 6 @ 30¢ fill, sold 28¢ (−$0.20 net, saved ~$1.60 vs likely $0 settlement)
- **Slack pull:** Manual this morning (auto-pull timed out). Logs in `C:\Reports\slack_grabber.log`.
- **PC:** Awake, bot processes running.

---

## 13. Immediate next steps (in order)

1. **Today:** Watch Austin settle. Do nothing else.
2. **Tomorrow morning:** Check if Slack auto-pull worked. If not, manual.
3. **This week (decide which first):**
   - (a) Ship A7 entry guard — would have caught MIN today
   - (b) Migrate Slack to bot token — fixes morning fragility
   - (c) Both in parallel
4. **Then:** Pi planning. Order hardware. Set up Tailscale.
5. **Then:** Notifier (Telegram).
6. **Then:** UI scaffolding.
7. **Then:** First deposit ($25) once 5-day gate clears.

---

_Maintainer note: update §6, §10, §12 weekly. §11 only grows when a new bug history demands it._
