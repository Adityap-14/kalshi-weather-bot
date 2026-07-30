"""
pipeline.py

Continuous-re-evaluation orchestrator. Scheduled to run every 30 min throughout
the day. On each invocation:

  1. If today's PDF hasn't arrived yet → exit silently.
  2. Always refresh Pavlov scan + forecast cross-check (live data ages).
  3. Hash the combined inputs. If unchanged since last run → skip the LLM call.
  4. If inputs changed → run decision agent, write a versioned decisions-HHMM.json
     plus update decisions.json / decisions.md to the latest.
  5. Always regenerate dashboard.html so the UI shows fresh data.
"""

import hashlib
import os
import shutil
import subprocess
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

REPORTS_ROOT = Path(r"C:\Reports\PurpleSalmon")
LOG_PATH = Path(r"C:\Reports\pipeline.log")
SCRIPTS_DIR = Path(r"C:\Users\prabh\Downloads\Hackerthon\kalshi-bot")
PYTHON = r"C:\Users\prabh\AppData\Local\Python\bin\python.exe"


def log(msg: str) -> None:
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}\n"
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open("a", encoding="utf-8") as f:
        f.write(line)
    print(line, end="")


def run_step_args(name: str, script: str, args: list[str],
                  extra_env: dict[str, str] | None = None) -> bool:
    """Like run_step but lets the caller pass positional args (e.g. a date).
    Shares env-loading logic so subprocess sees Kalshi creds + LLM keys."""
    log(f"START {name}")
    env = os.environ.copy()
    for var in ("ANTHROPIC_API_KEY", "GROQ_API_KEY", "NVIDIA_API_KEY",
                "OPENAI_API_KEY", "KALSHI_API_KEY_ID", "KALSHI_PRIVATE_KEY_PATH"):
        if env.get(var):
            continue
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
                env[var], _ = winreg.QueryValueEx(k, var)
        except Exception:
            pass
    env.setdefault("PYTHONIOENCODING", "utf-8")
    if extra_env:
        env.update(extra_env)
    try:
        proc = subprocess.run(
            [PYTHON, str(SCRIPTS_DIR / script), *args],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=600, env=env,
        )
        if proc.returncode != 0:
            log(f"FAIL  {name} rc={proc.returncode}")
            log(f"  stderr: {proc.stderr[-500:]}")
            return False
        log(f"OK    {name}")
        return True
    except Exception as e:
        log(f"ERROR {name}: {e}")
        return False


def run_step(name: str, script: str,
             extra_env: dict[str, str] | None = None) -> bool:
    log(f"START {name}")
    env = os.environ.copy()
    # Load user-scope env vars (set via setx) — scheduled tasks don't always
    # inherit them. Load every LLM provider key + Kalshi creds so child
    # subprocesses (decision_agent, live_trader, etc.) have what they need.
    for var in ("ANTHROPIC_API_KEY", "GROQ_API_KEY", "NVIDIA_API_KEY",
                "OPENAI_API_KEY", "KALSHI_API_KEY_ID", "KALSHI_PRIVATE_KEY_PATH"):
        if env.get(var):
            continue
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
                env[var], _ = winreg.QueryValueEx(k, var)
        except Exception:
            pass
    env.setdefault("PYTHONIOENCODING", "utf-8")
    if extra_env:
        env.update(extra_env)
    try:
        proc = subprocess.run(
            [PYTHON, str(SCRIPTS_DIR / script)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=600,
            env=env,
        )
        if proc.returncode != 0:
            log(f"FAIL  {name} rc={proc.returncode}")
            log(f"  stdout: {proc.stdout[-500:]}")
            log(f"  stderr: {proc.stderr[-500:]}")
            return False
        log(f"OK    {name}")
        return True
    except Exception as e:
        log(f"ERROR {name}: {e}")
        return False


FRESHNESS_MAX_MINUTES = 20


def inputs_stale(today_dir: Path) -> tuple[bool, str]:
    """Refuse to run decision_agent / live_trader on stale critical inputs."""
    required = ("forecast-check.json", "kalshi-prices.json", "pavlov-scan.json")
    now_ts = datetime.now().timestamp()
    for name in required:
        p = today_dir / name
        if not p.exists():
            return True, f"{name} missing"
        age_min = (now_ts - p.stat().st_mtime) / 60.0
        if age_min > FRESHNESS_MAX_MINUTES:
            return True, f"{name} is {age_min:.1f}m old (>{FRESHNESS_MAX_MINUTES}m)"
    return False, ""


def hash_inputs(today_dir: Path) -> str:
    """SHA over the four input files. Changes when any of them changes."""
    h = hashlib.sha256()
    for name in ("pavlov-scan.json", "kalshi-prices.json", "forecast-check.json",
                 "maxwell-overrides.json", "slack-messages.txt"):
        p = today_dir / name
        if p.exists():
            h.update(p.read_bytes())
    for pdf in sorted(today_dir.glob("*Issue*.pdf")):
        h.update(pdf.read_bytes())
    return h.hexdigest()[:16]


def main() -> int:
    today_dir = REPORTS_ROOT / date.today().isoformat()
    today_dir.mkdir(parents=True, exist_ok=True)

    # SOURCE REPOINT (6/4): Maxwell's Slack PDF is dead; the live source is now
    # the PAVLOV AGENT V-protocol report, scraped by the dedicated "Purple
    # Salmon Pavlov Agent" task into pavlov-agent.jsonl. We do NOT re-scrape here
    # (a second Playwright context on the shared profile would deadlock) — we
    # only adapt the latest captured snapshot into the legacy pavlov-scan.json +
    # agent-plan.txt that the rest of the pipeline already consumes.
    if not run_step("pavlov_agent_adapter", "pavlov_agent_adapter.py"):
        log("WARN  pavlov_agent_adapter failed — continuing with previous scan")

    has_pdf = any(today_dir.glob("*Issue*.pdf"))
    has_agent_plan = (today_dir / "agent-plan.txt").exists()
    if not has_pdf and not has_agent_plan:
        log("WAIT  no PDF and no Pavlov agent report yet today")
        return 0

    log("RUN   refreshing live inputs")

    if not run_step("kalshi_live_prices", "kalshi_live_prices.py"):
        log("WARN  kalshi_live_prices failed — freshness gate will block live trading if stale")

    if not run_step("forecast_check", "forecast_check.py"):
        log("WARN  forecast_check failed — continuing with previous data")

    if not run_step("pavlov_validator", "pavlov_validator.py"):
        log("WARN  pavlov_validator failed — Pavlov data treated as full trust")

    if not run_step("locked_in_detector", "locked_in_detector.py"):
        log("WARN  locked_in_detector failed — locked markets won't be detected")

    if not run_step("maxwell_updates", "maxwell_updates.py"):
        log("WARN  maxwell_updates failed — mid-day overrides won't be honored")

    # Freshness gate: if forecast-check.json is stale, peak_past flag is
    # unreliable. Skip decision_agent + traders rather than act on bad data.
    stale, why = inputs_stale(today_dir)
    if stale:
        log(f"SKIP  freshness gate: {why}")
        if not run_step("dashboard", "dashboard_generator.py"):
            log("WARN  dashboard regen failed")
        return 0

    # Hash inputs to decide whether the LLM needs a fresh decision
    cur_hash = hash_inputs(today_dir)
    last_hash_file = today_dir / ".inputs-hash"
    prev_hash = last_hash_file.read_text(encoding="utf-8").strip() if last_hash_file.exists() else ""

    decisions_dir = today_dir / "decisions"
    decisions_dir.mkdir(exist_ok=True)

    disable_live_entries = False

    if cur_hash == prev_hash and (today_dir / "decisions.json").exists():
        log(f"SKIP  inputs unchanged (hash={cur_hash}); not re-running agent")
    else:
        log(f"DIFF  inputs hash {prev_hash or '(new)'} -> {cur_hash}; running agent")
        if not run_step("decision_agent", "decision_agent.py"):
            # CRITICAL FALLBACK (5/21): previously returned 2 here, killing the
            # entire pipeline tick. Result: no live_trader, no check_exits, open
            # positions stranded. New behavior: if decisions.json already exists
            # from earlier today, fall back to it. Continue with paper/live/dash.
            # Stale-decision risk is bounded — by next tick LLM will likely succeed.
            if (today_dir / "decisions.json").exists():
                log("FAIL  decision_agent — using STALE prior decisions.json to continue")
                log("WARN  decisions are not fresh; disabling new live entries this tick")
                disable_live_entries = True
                # Don't update hash — try again next tick
            else:
                # No fallback available — first run of day, can't continue
                log("FAIL  decision_agent — no prior decisions.json, cannot continue")
                return 2
        else:
            last_hash_file.write_text(cur_hash, encoding="utf-8")
            # Snapshot a versioned copy
            stamp = datetime.now().strftime("%H%M")
            for ext in ("json", "md"):
                src = today_dir / f"decisions.{ext}"
                if src.exists():
                    shutil.copy2(src, decisions_dir / f"decisions-{stamp}.{ext}")
            log(f"SAVE  decisions-{stamp} snapshotted")

    # Paper watcher: opens/closes simulated positions based on decisions + live data
    if not run_step("paper_watcher", "paper_watcher.py"):
        log("WARN  paper_watcher failed")

    # Live trader: places real Kalshi orders if DRY_RUN=False (defaults True)
    live_env = {"PURPLE_SALMON_DISABLE_ENTRIES": "1"} if disable_live_entries else None
    if not run_step("live_trader", "live_trader.py", extra_env=live_env):
        log("WARN  live_trader failed")

    # Late-day arb scanner: only fires when balance ≥ $50 AND time is 3-6 PM local
    if not run_step("late_day_trader", "late_day_trader.py", extra_env=live_env):
        log("WARN  late_day_trader failed")

    # Backfill yesterday's maxwell-audit ONCE per day. Settlements aren't
    # final until after market close (~5 PM CT). Marker file prevents repeat.
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    audit_marker = today_dir / ".audit-backfilled"
    needs_backfill = (
        not audit_marker.exists()
        or audit_marker.read_text(encoding="utf-8").strip() != yesterday
    )
    if needs_backfill:
        if run_step_args("maxwell_audit_yesterday", "maxwell_audit.py", [yesterday]):
            audit_marker.write_text(yesterday, encoding="utf-8")

    # Refresh the empirical hit-rate table from all paired decisions+audit on
    # disk. MEASUREMENT ONLY — no trade gating reads track_record.json yet.
    if not run_step("track_record", "track_record.py"):
        log("WARN  track_record failed")

    # Always regenerate dashboard so it stays current
    if not run_step("dashboard", "dashboard_generator.py"):
        log("WARN  dashboard regen failed")

    # Human-readable timeline.md for today — combines live-trades.jsonl,
    # decisions snapshot, and current account state into one narrative file.
    if not run_step("timeline", "timeline_generator.py"):
        log("WARN  timeline regen failed")

    # Append settled-pick outcomes to cumulative pick-outcomes.jsonl ledger.
    # Idempotent per (date, ticker). Skips picks that haven't settled yet.
    if not run_step("pick_outcomes_logger", "pick_outcomes_logger.py"):
        log("WARN  pick_outcomes_logger failed")

    # Per-tick deterministic snapshot — single source of truth for "what bot
    # saw at tick T". Unlocks accurate backtest replay.
    if not run_step("trade_ledger", "trade_ledger.py"):
        log("WARN  trade_ledger failed")

    if not run_step("max_vs_ours_scoreboard", "max_vs_ours_scoreboard.py"):
        log("WARN  max_vs_ours_scoreboard failed")

    if not run_step("tick_snapshot", "tick_snapshot.py"):
        log("WARN  tick_snapshot failed")

    # Balance tracker: detects user deposits → 24h soak period to cap sizing
    if not run_step("balance_tracker", "balance_tracker.py"):
        log("WARN  balance_tracker failed")

    # Correlation detector: flag when multiple open positions share systemic risk
    if not run_step("correlation_detector", "correlation_detector.py"):
        log("WARN  correlation_detector failed")

    # Shadow strategy logger: each tick, log the trade every candidate strategy
    # (raw_maxwell baseline vs nowcast vs terminal_lock) WOULD make. NO real
    # orders. shadow_score.py ranks them vs raw — promote only what beats raw.
    if not run_step("shadow_log", "shadow_log.py"):
        log("WARN  shadow_log failed")

    # Position watchdog: flag mid-day divergence (temp tracking below/above box,
    # sources disagree, market repriced away, storms) for each APPROVED pick.
    # Alerts only — does not trade. Writes <date>/watchdog.md.
    if not run_step("position_watchdog", "position_watchdog.py"):
        log("WARN  position_watchdog failed")

    # Shadow leg tracker: compare actual leg vs market-consensus leg each tick.
    # Answers "would the highest-bid leg in Maxwell's box have done better?"
    if not run_step("shadow_leg_tracker", "shadow_leg_tracker.py"):
        log("WARN  shadow_leg_tracker failed")

    # Orderbook check: fetch depth for all live positions; log thin/wide markets.
    if not run_step("orderbook_check", "orderbook_check.py"):
        log("WARN  orderbook_check failed")

    # Daily attribution: aggregate today's P&L by strategy, stop effectiveness, etc.
    if not run_step("daily_attribution", "daily_attribution.py"):
        log("WARN  daily_attribution failed")

    log("DONE  pipeline iteration complete")
    return 0


if __name__ == "__main__":
    sys.exit(main())
