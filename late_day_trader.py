"""
late_day_trader.py

Late-day arbitrage trader. Wired into pipeline. Only fires when:
  1. Account balance ≥ MIN_BALANCE_FOR_ARBS (avoids burning small accounts)
  2. Local time is in the window (3-5 PM CT — when day peak is known but
     Kalshi hasn't snapped to 1/99)
  3. There's a candidate: Kalshi ask 80-95¢ AND multi-source consensus
     puts the day's peak solidly inside that box AND day is cooling
  4. Per-position cap respected, kill switch off, daily loss cap not hit

Conservative — buys 1 contract at a time. Smart sell logic NOT used here
since these are buys; the exit is settlement.

Output: appends events to live-trades.jsonl with type ARB_*
"""

import json
import os
import sys
import uuid
from datetime import date, datetime
from pathlib import Path

import requests

from kalshi_auth import KalshiClient
from live_trader import (
    KILL_SWITCH_FILE,
    DAILY_MAX_LOSS_DOLLARS,
    log_event,
    today_dir,
    todays_pl_full,
    kill_switch_active,
)

MIN_BALANCE_FOR_ARBS = 50.00     # routine arb minimum
MIN_BALANCE_FOR_RECYCLE = 5.00   # post-stop-loss redeploy: lower bar
MIN_ASK_C = 80                   # buy floor (below = real risk of miss)
MAX_ASK_C = 95                   # buy ceiling (above = not enough profit)
MIN_INSIDE_BOX_F = 0.5           # consensus must be ≥0.5°F inside box edges
MAX_CONSENSUS_SPREAD_F = 1.0     # 4-source spread must agree tightly
LATE_WINDOW_HOURS = range(11, 17)  # 11 AM - 5 PM PDT
# Window covers all US timezones' afternoon peak (5/21 revision):
#   Eastern (ATL/NYC/BOS/DC/PHIL/MIA) peak 14-16 EDT = 11-13 PDT — earlier than us
#   Central (CHI/AUS/HOU/SATX/NOLA/DAL/OKC) peak 14-17 CDT = 12-15 PDT
#   Mountain (DEN/PHX) peak 14-17 MDT = 13-16 PDT
#   Pacific (LA/SF/SEA/LV) peak 14-18 PDT = 14-18 PDT
# Old 14-17 PDT was 17-20 ET — eastern already locked at 99¢, missed all arbs.
# locked_in_detector still verifies peak-past math per city's actual local
# time, so we're not entering on pre-peak guesses regardless of clock time.
MAX_ARB_POSITIONS_PER_DAY = 6
RECYCLE_LOOKBACK_MIN = 30
# Sizing: 1/4 Kelly per arb, capped absolutely
ARB_PCT_OF_BALANCE = 0.10        # max 10% of cash per arb (1/4 Kelly territory)
ARB_MAX_DOLLARS = 5.00           # absolute cap regardless of balance
DRY_RUN = ((os.environ.get("KALSHI_LIVE") or "").strip().lower() not in {"1", "true", "yes", "on"}
           or (os.environ.get("KALSHI_DRY_RUN") or "").strip().lower() in {"1", "true", "yes", "on"})
DISABLE_NEW_ENTRIES = (os.environ.get("PURPLE_SALMON_DISABLE_ENTRIES") or "").strip().lower() in {
    "1", "true", "yes", "on"
}

CITIES = {
    "Atlanta": "KXHIGHTATL", "Austin": "KXHIGHAUS", "Boston": "KXHIGHTBOS",
    "Chicago": "KXHIGHCHI", "Dallas": "KXHIGHTDAL", "DC": "KXHIGHTDC",
    "Denver": "KXHIGHDEN", "Houston": "KXHIGHTHOU", "Las Vegas": "KXHIGHTLV",
    "LA": "KXHIGHLAX", "Miami": "KXHIGHMIA", "Minneapolis": "KXHIGHTMIN",
    "New Orleans": "KXHIGHTNOLA", "NYC": "KXHIGHNY", "OKC": "KXHIGHTOKC",
    "Philadelphia": "KXHIGHPHIL", "Phoenix": "KXHIGHTPHX",
    "San Antonio": "KXHIGHTSATX", "San Francisco": "KXHIGHTSFO",
    "Seattle": "KXHIGHTSEA",
}
MONTHS = ["JAN","FEB","MAR","APR","MAY","JUN","JUL","AUG","SEP","OCT","NOV","DEC"]


def event_ticker(series: str, d: date) -> str:
    return f"{series}-{d.strftime('%y')}{MONTHS[d.month-1]}{d.day:02d}"


def unredeemed_stop_loss() -> dict | None:
    """If there's a recent stop-loss exit that hasn't been recycled yet, return
    that event. Used to trigger an out-of-window arb buy with the freed cash."""
    log_path = today_dir() / "live-trades.jsonl"
    if not log_path.exists():
        return None
    stops: list[dict] = []
    recycles_after: dict[str, list[str]] = {}
    for line in log_path.read_text(encoding="utf-8").splitlines():
        try:
            ev = json.loads(line)
        except Exception:
            continue
        t = ev.get("type")
        if t == "EXIT_PLACED":
            reason = (ev.get("reason") or "").lower()
            if any(k in reason for k in ("hard stop", "trailing stop", "price stop", "peak")):
                stops.append(ev)
        elif t == "ARB_PLACED" and ev.get("recycle_of"):
            recycles_after.setdefault(ev["recycle_of"], []).append(ev.get("ts", ""))
    if not stops:
        return None
    # Take the latest stop
    latest = stops[-1]
    stop_ref = latest.get("ts")
    # Has it already been recycled?
    if stop_ref in recycles_after:
        return None
    # Check it's within the lookback window
    try:
        ts = datetime.fromisoformat(stop_ref)
        if (datetime.now() - ts).total_seconds() / 60 > RECYCLE_LOOKBACK_MIN:
            return None
    except Exception:
        return None
    return latest


def count_arbs_today() -> int:
    log_path = today_dir() / "live-trades.jsonl"
    if not log_path.exists():
        return 0
    n = 0
    for line in log_path.read_text(encoding="utf-8").splitlines():
        try:
            ev = json.loads(line)
        except Exception:
            continue
        if ev.get("type") == "ARB_PLACED":
            n += 1
    return n


def find_locked_yes_candidates() -> list[dict]:
    """Read locked-in.json and surface YES locks where Kalshi ask < 97¢.
    These are mathematically resolved markets the bot can grab cheaply."""
    p = today_dir() / "locked-in.json"
    if not p.exists():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return []
    out = []
    for e in data.get("locked_yes") or []:
        ask = e.get("yes_ask_cents")
        if ask is None or ask <= 0 or ask >= 97:
            continue
        out.append({
            "city": e["city"],
            "ticker": e["ticker"],
            "box": f"{int(e['floor_f'])}-{int(e['ceiling_f'])}",
            "ask_c": ask,
            "consensus_f": e.get("peak_so_far_f"),
            "inside_margin_f": 99.0,  # locked = effectively infinite edge
            "locked": True,
            "reason": e.get("reason"),
        })
    return out


def find_candidates(forecast: dict) -> list[dict]:
    today = date.today()
    out: list[dict] = []
    for city, series in CITIES.items():
        ev = event_ticker(series, today)
        try:
            r = requests.get(f"https://api.elections.kalshi.com/v1/events/{ev}", timeout=8)
            if r.status_code != 200:
                continue
            markets = (r.json().get("event") or r.json()).get("markets") or []
        except Exception:
            continue
        v = forecast.get("cities", {}).get(city, {}) or {}
        cons_obj = v.get("consensus_peak_f") or {}
        consensus = cons_obj.get("median_f")
        spread = cons_obj.get("spread_f") or 999
        obs = v.get("station_obs") or {}
        peak = obs.get("peak_so_far_f")
        current = obs.get("temp_f")
        if consensus is None or spread > MAX_CONSENSUS_SPREAD_F:
            continue
        cooling = peak is not None and current is not None and current < peak - 2
        if not cooling:
            continue
        for m in markets:
            if m.get("strike_type") != "between":
                continue
            floor = m.get("floor_strike"); cap = m.get("cap_strike"); ask = m.get("yes_ask")
            if floor is None or cap is None or ask is None:
                continue
            if not (MIN_ASK_C <= ask <= MAX_ASK_C):
                continue
            margin = min(consensus - float(floor), float(cap) - consensus)
            if margin < MIN_INSIDE_BOX_F:
                continue
            out.append({
                "city": city,
                "ticker": m.get("ticker_name") or m.get("ticker"),
                "box": f"{int(floor)}-{int(cap)}",
                "ask_c": int(ask),
                "consensus_f": consensus,
                "inside_margin_f": round(margin, 2),
            })
    return out


def main() -> int:
    if DISABLE_NEW_ENTRIES:
        log_event({"type": "ARB_SKIP", "reason": "PURPLE_SALMON_DISABLE_ENTRIES=1"})
        return 0

    now = datetime.now()
    # RECYCLE mode bypasses the time window — if a stop-loss just fired we
    # redeploy the freed cash. LOCKED_YES candidates also bypass — they're
    # mathematically resolved, time-of-day doesn't matter.
    stop_event = unredeemed_stop_loss()
    is_recycle = stop_event is not None
    in_window = now.hour in LATE_WINDOW_HOURS
    has_locked = len(find_locked_yes_candidates()) > 0
    if not in_window and not is_recycle and not has_locked:
        return 0  # silent — no trigger

    forecast = (today_dir() / "forecast-check.json")
    if not forecast.exists():
        return 0
    forecast_data = json.loads(forecast.read_text(encoding="utf-8"))

    client = KalshiClient()
    bal = client.get_balance()
    if not bal:
        log_event({"type": "ARB_SKIP", "reason": "could not fetch balance"})
        return 0
    cash = float(bal.get("balance", 0)) / 100.0

    # Balance gate: lower threshold when recycling a recent stop-loss
    min_bal = MIN_BALANCE_FOR_RECYCLE if is_recycle else MIN_BALANCE_FOR_ARBS
    if cash < min_bal:
        return 0

    realized_pl, worst_case_pl = todays_pl_full(client)
    blocked, why = kill_switch_active(realized_pl, worst_case_pl)
    if blocked:
        log_event({"type": "ARB_KILL_BLOCKED", "reason": why})
        return 0

    if count_arbs_today() >= MAX_ARB_POSITIONS_PER_DAY:
        log_event({"type": "ARB_SKIP", "reason": f"already placed {MAX_ARB_POSITIONS_PER_DAY} arbs today"})
        return 0

    # LOCKED_YES candidates take precedence — these are mathematically locked,
    # not just consensus-based. They fire anytime (no time window, no balance gate
    # beyond having the cash to buy 1 contract).
    locked = find_locked_yes_candidates()
    candidates = locked + find_candidates(forecast_data)

    log_event({
        "type": "ARB_SCAN",
        "locked_yes": len(locked),
        "consensus_candidates": len(candidates) - len(locked),
        "balance": cash,
        "mode": "RECYCLE" if is_recycle else "ROUTINE",
        "recycle_of": (stop_event or {}).get("ts"),
    })

    recycle_ref = (stop_event or {}).get("ts") if is_recycle else None
    placed_count = 0
    for c in candidates:
        # Size scales with balance: 1/4 Kelly (~10% of cash), absolute cap $5.
        # If even 1 contract exceeds 20% of cash, SKIP (we'd over-deploy).
        per_contract = c["ask_c"] / 100.0
        budget = min(cash * ARB_PCT_OF_BALANCE, ARB_MAX_DOLLARS)
        if is_recycle:
            budget = min(budget, 1.50)
        # Use whichever is tighter: kelly budget or 20% absolute cap
        hard_cap = cash * 0.20
        budget = min(budget, hard_cap)
        count = int(budget // per_contract)
        if count < 1:
            log_event({"type": "ARB_SKIP", "city": c["city"], "ticker": c["ticker"],
                       "reason": f"budget ${budget:.2f} < per-contract cost ${per_contract:.2f}"})
            continue
        cost_dollars = count * per_contract
        if cost_dollars > cash:
            log_event({"type": "ARB_SKIP", "city": c["city"], "ticker": c["ticker"],
                       "reason": f"cost ${cost_dollars:.2f} > available cash ${cash:.2f}"})
            continue
        order_body = {
            "ticker": c["ticker"],
            "client_order_id": str(uuid.uuid4()),
            "side": "yes",
            "type": "limit",
            "action": "buy",
            "yes_price": c["ask_c"],
            "count": count,
            "post_only": False,
        }
        if DRY_RUN:
            log_event({"type": "ARB_DRY_RUN", "city": c["city"], "ticker": c["ticker"],
                       "would_place": order_body, "edge": 100 - c["ask_c"],
                       "recycle_of": recycle_ref})
            continue
        log_event({"type": "ARB_ATTEMPT", "city": c["city"], "ticker": c["ticker"], "order": order_body,
                   "consensus_f": c["consensus_f"], "inside_margin": c["inside_margin_f"],
                   "recycle_of": recycle_ref})
        resp = client.place_order(order_body)
        if not resp:
            log_event({"type": "ARB_FAILED", "ticker": c["ticker"], "recycle_of": recycle_ref})
            continue
        log_event({"type": "ARB_PLACED", "city": c["city"], "ticker": c["ticker"],
                   "order_id": (resp.get("order") or {}).get("order_id"),
                   "expected_profit_c": 100 - c["ask_c"],
                   "recycle_of": recycle_ref})
        cash -= cost_dollars
        placed_count += 1
        # In recycle mode, only place ONE redeploy per stop-loss
        if is_recycle and placed_count >= 1:
            break
        if cash < min_bal:
            break
    return 0


if __name__ == "__main__":
    sys.exit(main())
