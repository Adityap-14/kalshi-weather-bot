"""
live_trader.py

Places real Kalshi orders for matrix ENTER decisions — with HARD safeguards:

  - DRY_RUN flag (default TRUE) — must be explicitly set to False to place orders
  - Kill switch file (C:\\Reports\\KILL) — touch this and no order will ever fire
  - Daily realized-loss cap ($20 default) — checked against today's fills
  - Per-position dollar cap ($5 default) — orders bigger than this are refused
  - Maximum 1 order per (ticker, day) — never duplicate

State of trades placed is logged to:
  C:\\Reports\\PurpleSalmon\\<date>\\live-trades.jsonl
"""

import json
import os
import sys
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path

from kalshi_auth import KalshiClient
from leg_selector import select_kalshi_market
from paper_watcher import (
    is_entry_triggered,
    kalshi_market_for,
    load_json,
    parse_entry_trigger,
    today_dir,
)

def _env_flag(name: str) -> bool:
    return (os.environ.get(name) or "").strip().lower() in {"1", "true", "yes", "on"}


# Direct script runs are dry-run by default. Scheduled/live runners must opt in.
DRY_RUN = (not _env_flag("KALSHI_LIVE")) or _env_flag("KALSHI_DRY_RUN")
DISABLE_NEW_ENTRIES = _env_flag("PURPLE_SALMON_DISABLE_ENTRIES")
DAILY_MAX_LOSS_DOLLARS = 5.0    # tight cap; account balance ~$7.65
ROLLING_DRAWDOWN_LOOKBACK_DAYS = 7
ROLLING_DRAWDOWN_LIMIT_DOLLARS = 15.0  # 7-day cumulative loss cap
PER_POSITION_MAX_DOLLARS = 2.0  # max 3 concurrent positions on this balance
PROJECTED_FEE_BUFFER_DOLLARS = 0.10
KILL_SWITCH_FILE = Path(r"C:\Reports\KILL")
ORDERS_LOG_NAME = "live-trades.jsonl"

# Safety net: refuse when Kalshi's ask is below this threshold. In the morning
# legit Maxwell setups sit at 30-70¢. If the market is already at <15¢ that
# means either the market has resolved (we're trading too late) OR something
# big has happened that even Maxwell hasn't seen yet. Either way, don't enter.
KALSHI_MIN_ASK_C = 15
# Refuse when ask is too high — no profit margin left.
KALSHI_MAX_ASK_C = 95
# Price discipline: don't pay more than Maxwell's published entry price + this
# tolerance. If the live ask is well above his stated entry, the market has
# already priced his read (edge decayed) — skip rather than chase.
PRICE_TOLERANCE_C = 5

# Exit thresholds. Trailing stop = "lose X% of the best price we've seen".
TRAILING_STOP_PCT = 0.45          # sell if bid drops 45% from peak ask seen (was 0.30)
TRAILING_GAP_C = 25               # bid must be at least 25¢ below peak ask (was 15)
TRAILING_MIN_PROFIT_C = 10        # peak must be at least 10¢ above fill before trail fires (was 5)
# Loosened 5/21 — Minneapolis 5/21 was sold at 56¢ via trailing stop with peak 74¢
# (old trail floor=59); then settled YES at $1. Tight trail killed a winner.
# Backtester showed 30% hard stop also wins vs 50% — pattern: weather markets
# dip then recover. Wider trail gap + min profit gate prevents premature exits.
TAKE_PROFIT_ASK_C = 95            # lock gains
HARD_PRICE_FLOOR_PCT = 0.35       # absolute stop — sell if price ≤ 35% of fill

# MAXWELL-PRIORITY MODE (5/25 audit-driven):
# 5 of 10 historical losses were UNNECESSARY stops on winners (Maxwell's
# picks that bot exited prematurely). Cumulative cost: ~$6 in killed wins.
# Toggle: suppress matrix-flip + trailing-stop. Keep hard-stop (catastrophic),
# take-profit, peak-breach, arb-thesis, Maxwell's playbook (with fixed parser).
ENABLE_MATRIX_FLIP_EXIT = False   # was True — killed 5/16 Austin, 5/21 Minneapolis winners
ENABLE_TRAILING_STOP = False      # was True — killed Minneapolis 5/21 at 56¢ (settled $1)
ENABLE_PEAK_BREACH_EXIT = True    # kept — 2/2 historically protective (Atlanta+DC 5/18)


def log_event(event: dict) -> None:
    today_dir().mkdir(parents=True, exist_ok=True)
    log_path = today_dir() / ORDERS_LOG_NAME
    event = {"ts": datetime.now().isoformat(timespec="seconds"), **event}
    with log_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(event) + "\n")
    tag = event.get("type", "EVENT")
    print(f"[{tag}] {json.dumps({k: v for k, v in event.items() if k != 'ts'})[:200]}")


def already_traded_today(ticker: str) -> bool:
    """True only if we have an active position for this ticker today.
    A prior order that was CANCEL_STALE'd (market ran away) is NOT a trade —
    we want to allow a re-entry at the new price on the next tick."""
    log_path = today_dir() / ORDERS_LOG_NAME
    if not log_path.exists():
        return False
    last_state: str | None = None
    for line in log_path.read_text(encoding="utf-8").splitlines():
        try:
            ev = json.loads(line)
        except Exception:
            continue
        if ev.get("ticker") != ticker:
            continue
        t = ev.get("type")
        if t in ("ORDER_PLACED", "ORDER_FILLED", "ARB_PLACED"):
            last_state = "ACTIVE"
        elif t in ("CANCEL_STALE", "ORDER_FAILED"):
            last_state = "CLEARED"
        elif t == "FILL_OUTCOME":
            # Treat fully-canceled (filled=0) as cleared; any fill = active.
            if (ev.get("filled") or 0) > 0:
                last_state = "ACTIVE"
            elif ev.get("status") in ("canceled", "cancelled"):
                last_state = "CLEARED"
    return last_state == "ACTIVE"


def city_pair_complete_today(city: str) -> bool:
    """True if we already placed 2+ orders for this city today (pair is done).
    Prevents a 3rd box being entered if box selection drifts on a later tick."""
    log_path = today_dir() / ORDERS_LOG_NAME
    if not log_path.exists():
        return False
    count = 0
    for line in log_path.read_text(encoding="utf-8").splitlines():
        try:
            ev = json.loads(line)
        except Exception:
            continue
        if ev.get("type") in ("ORDER_PLACED", "ARB_PLACED") and ev.get("city") == city:
            count += 1
            if count >= 2:
                return True
    return False



def todays_pl_full(client: KalshiClient) -> tuple[float, float]:
    """Return (realized_pl, worst_case_pl) for today's positions.

    worst_case = realized + (estimated_loss_if_position_crashed)
    where estimated_loss uses CURRENT market value (bid × count) not cost basis.
    For a position bought at 50¢ now trading at 95¢ bid, the realistic worst
    case is losing 95¢ (not 50¢ — Kalshi can't refund cost basis we no longer
    have in market terms). Conservative because we use bid (sell-side).

    Previous bug (5/20): used cost basis which treated user's 92¢ terminal hedge
    on Houston (almost certainly settling YES) as $6.50 full-loss risk → kill
    switch fired unnecessarily, blocking exits.
    """
    pos = client.get_positions()
    if not pos:
        return 0.0, 0.0
    today_iso = date.today().isoformat()
    realized = 0.0
    open_loss_risk = 0.0

    # Pull current Kalshi prices for live valuation
    snapshot = {}
    try:
        snap_path = today_dir() / "kalshi-prices.json"
        if snap_path.exists():
            snapshot = json.loads(snap_path.read_text(encoding="utf-8")) or {}
    except Exception:
        pass
    by_ticker = (snapshot.get("by_ticker") or {})

    # Build set of tickers we opened today from live-trades log.
    # Filtering by last_updated_ts is unreliable — prior-day positions that
    # settle today get their timestamp bumped to today, contaminating the P&L.
    todays_tickers: set[str] = set()
    log_path = today_dir() / ORDERS_LOG_NAME
    if log_path.exists():
        for _line in log_path.read_text(encoding="utf-8").splitlines():
            try:
                _ev = json.loads(_line)
                if _ev.get("type") in ("ORDER_PLACED", "ARB_PLACED") and _ev.get("ticker"):
                    todays_tickers.add(_ev["ticker"])
            except Exception:
                pass

    for p in pos.get("market_positions") or []:
        if p.get("ticker", "") not in todays_tickers:
            continue
        try:
            realized += float(p.get("realized_pnl_dollars") or 0)
            fp = float(p.get("position_fp") or 0)
            if fp <= 0:
                continue
            ticker = p.get("ticker", "")
            km = by_ticker.get(ticker) or {}
            # Use current bid as realistic liquidation value.
            # Fall back to last, then 50% of cost basis as conservative default.
            bid = km.get("yes_bid_cents")
            last = km.get("last_price_cents")
            if bid is not None and bid >= 0:
                current_price_c = bid
            elif last is not None and last > 0:
                current_price_c = last
            else:
                current_price_c = None

            # SETTLEMENT-IMMINENCE guard: if market is trading ≥95¢, it's
            # essentially resolved YES — probability of crash to $0 is
            # negligible. Don't count as kill-switch risk. Similarly ≤5¢
            # already resolved NO (loss already realized in market value).
            if current_price_c is None:
                # No price data — fall back to small conservative estimate
                open_loss_risk += 0.10 * fp  # 10¢ per contract placeholder
            elif current_price_c >= 95:
                # Settled YES imminently — no meaningful crash risk
                pass
            elif current_price_c <= 5:
                # Settled NO imminently — value already at floor, no further loss
                pass
            else:
                # Real risk: could lose current market value
                open_loss_risk += (current_price_c / 100) * fp
        except Exception:
            pass
    worst_case = realized - open_loss_risk
    return realized, worst_case


def rolling_drawdown_dollars(lookback_days: int = ROLLING_DRAWDOWN_LOOKBACK_DAYS) -> float:
    """Sum realized P&L from pick-outcomes.jsonl over last N days.
    Returns negative number for net loss, positive for profit."""
    ledger = Path(r"C:\Reports\PurpleSalmon\pick-outcomes.jsonl")
    if not ledger.exists():
        return 0.0
    cutoff = (date.today() - timedelta(days=lookback_days)).isoformat()
    total = 0.0
    for line in ledger.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
            if row.get("date", "") >= cutoff:
                total += float(row.get("realized_pl") or 0)
        except Exception:
            continue
    return total


def kill_switch_active(realized_pl: float, worst_case_pl: float = None,
                       daily_max_loss: float = None) -> tuple[bool, str | None]:
    # daily_max_loss defaults to the static constant, but main() passes a
    # BALANCE-RELATIVE cap so the limit can never exceed the live bankroll
    # (audit: a fixed $5 cap on a ~$4 account couldn't prevent a wipeout).
    cap = DAILY_MAX_LOSS_DOLLARS if daily_max_loss is None else daily_max_loss
    if KILL_SWITCH_FILE.exists():
        return True, f"kill switch file present: {KILL_SWITCH_FILE}"
    if realized_pl <= -cap:
        return True, f"daily loss cap hit: realized ${realized_pl:.2f} ≤ -${cap:.2f}"
    if worst_case_pl is not None and worst_case_pl <= -cap:
        return True, f"worst-case cap hit: ${worst_case_pl:.2f} ≤ -${cap:.2f} (realized + open exposure)"
    # Rolling drawdown halt: cumulative P&L over last N days
    rolling = rolling_drawdown_dollars()
    if rolling <= -ROLLING_DRAWDOWN_LIMIT_DOLLARS:
        return True, (f"rolling drawdown hit: {ROLLING_DRAWDOWN_LOOKBACK_DAYS}-day P&L "
                      f"${rolling:.2f} ≤ -${ROLLING_DRAWDOWN_LIMIT_DOLLARS} — pause new entries, exits still run")
    return False, None


def place_one_entry(
    client: KalshiClient,
    decision: dict,
    forecast: dict,
    kalshi_snapshot: dict,
    realized_pl: float,
    worst_case_pl: float | None = None,
    daily_max_loss: float | None = None,
) -> None:
    city = decision["city"]
    action = decision.get("action")
    pdf_status = (decision.get("pdf_status") or "").upper()
    # EXECUTE MAXWELL: trade only what HE published as APPROVED. His approve/
    # block call is the decision — NOT the bot's self-derived matrix score or
    # the (deleted) v7-ask anchor. If pdf_status is missing (e.g. a stale
    # pre-refactor decisions.json), fall back to requiring matrix ENTER —
    # never the removed anchor-override.
    if pdf_status:
        # EXECUTE MAXWELL: his APPROVED is the decision. We do NOT let the matrix's
        # own HARD_BLOCK (often-wrong score/peak logic, ~50% false positives per
        # audit) override him here — the real-time SANITY GATES below (source
        # spread, box overshoot/undershoot, dead/illiquid price, kill-switch) are
        # the safety layer. (e.g. they correctly skip a spread-14 Minneapolis.)
        if pdf_status != "APPROVED":
            log_event({"type": "SKIP_ORDER", "city": city,
                       "reason": f"Maxwell published {pdf_status} (not APPROVED) — not a trade"})
            return
    else:
        # Fallback: stale pre-refactor decisions.json with no pdf_status. Defer to
        # the matrix — require ENTER and honor its HARD_BLOCK safety veto.
        if action == "HARD_BLOCK":
            log_event({"type": "SKIP_ORDER", "city": city, "reason": "matrix HARD_BLOCK safety veto (no pdf_status)"})
            return
        if action != "ENTER":
            log_event({"type": "SKIP_ORDER", "city": city,
                       "reason": f"no pdf_status; matrix action={action} (not ENTER)"})
            return

    # Parse entry trigger to know the station + threshold
    trigger = parse_entry_trigger(decision.get("entry_trigger") or "")

    # Pre-trigger entry policy (5/19 post-mortem decision):
    # Bot missed 5 ENTERs in the last 4 days because price hit 100¢ before
    # the trigger fired. Maxwell enters pre-trigger and catches 30-60¢
    # prices. Average pair P&L on missed picks if we'd entered pre-trigger:
    # +$0.08 per pair after hard-stop losses. Edge is real but modest.
    #
    # Change: don't WAIT for trigger. Enter on first pipeline tick that
    # finds a reasonable ask. The hard stop + peak-breach exit catches
    # trajectory failures. Still LOG the trigger state for audit.
    triggered, temp, ts = (False, None, None)
    if trigger:
        triggered, temp, ts = is_entry_triggered(
            forecast, trigger["station"], trigger["threshold_f"])
        if not triggered:
            log_event({
                "type": "PRE_TRIGGER_ENTRY",
                "city": city,
                "reason": (f"station {trigger['station']} not yet at "
                           f"{trigger['threshold_f']}°F (peak={temp}) — "
                           f"entering pre-trigger to catch cheap price; "
                           f"hard stop covers trajectory failure"),
            })

    # ----- Gather signals -----
    from paper_watcher import pavlov_card_for
    pavlov_snapshot = load_json(today_dir() / "pavlov-scan.json")
    pcard = pavlov_card_for(pavlov_snapshot, city)
    pmargin = (pcard or {}).get("margin_cents")
    pcost = (pcard or {}).get("box_cost_cents")
    bf = decision.get("box_floor_f")
    bc = decision.get("box_ceiling_f")

    city_data = forecast.get("cities", {}).get(city, {})
    cons = city_data.get("consensus_peak_f") or {}
    actual_high = cons.get("median_f") or (pcard or {}).get("actual_high_f")

    # ----- Pick Kalshi market — MUST be a leg within Maxwell's box -----
    # Selection priority:
    # 1. Leg containing actual_high (current observed temperature)
    # 2. Leg containing Maxwell's NWS/OM point estimate (pdf_nws_f / pdf_om_f)
    # 3. Leg containing forecast consensus median
    # 4. Upper-middle leg by floor (temps land upper half of Maxwell range >70% of time)
    # Never pick cheapest-only: that always selects the LOWEST leg which is
    # systematically wrong (5/10 misses in 5/16-5/24 sample were wrong-box errors).
    market = None
    candidates: list[dict] = []
    box_method = None
    if bf is not None and bc is not None and kalshi_snapshot:
        cdata = (kalshi_snapshot.get("by_city") or {}).get(city) or {}
        candidates = []
        for m in cdata.get("markets") or []:
            if m.get("strike_type") != "between":
                continue
            floor = m.get("floor_strike"); cap = m.get("cap_strike")
            if floor is None or cap is None: continue
            # Must be a leg INSIDE Maxwell's box (floor >= bf, cap <= bc)
            if float(floor) >= float(bf) and float(cap) <= float(bc):
                candidates.append(m)

        def _find_containing(probe_f: float | None) -> dict | None:
            if probe_f is None:
                return None
            # Half-open [floor, cap): a probe at an integer boundary (e.g. 88.0)
            # belongs to the bucket whose FLOOR it is (B88.5 = 88-89), not the one
            # whose CAP it is (B87.5 = 87-88). Inclusive-on-both-ends used to round
            # such probes DOWN to the lower wing — 5/24 bought 70-71 vs the 72-73
            # winner; 5/25 bought the 87-88 wing. Half-open also makes the match
            # order-independent (only one bucket can contain a given probe).
            for m in candidates:
                if float(m["floor_strike"]) <= probe_f < float(m["cap_strike"]):
                    return m
            return None

        pdf_nws = decision.get("pdf_nws_f")
        pdf_om = decision.get("pdf_om_f")
        pdf_target = None
        if pdf_nws is not None and pdf_om is not None:
            pdf_target = (float(pdf_nws) + float(pdf_om)) / 2
        elif pdf_nws is not None:
            pdf_target = float(pdf_nws)
        elif pdf_om is not None:
            pdf_target = float(pdf_om)

        box_method = None
        # EXECUTE MAXWELL (primary): buy the exact leg his "MOMENTUM SINGLE:
        # Primary" line names. The bot's own box-midpoint selection below is now
        # only a FALLBACK for when his leg wasn't extracted or isn't a live
        # candidate. This is the source-of-truth that removes the leg-selection bug.
        mp_floor = decision.get("momentum_primary_leg_floor_f")
        mp_cap = decision.get("momentum_primary_leg_ceiling_f")
        if mp_floor is not None and mp_cap is not None:
            for m in candidates:
                if (float(m["floor_strike"]) == float(mp_floor)
                        and float(m["cap_strike"]) == float(mp_cap)):
                    market, box_method = m, "maxwell_momentum_primary"
                    break
        if market is None:
            if (m := _find_containing(actual_high)):
                market, box_method = m, "actual_high"
            elif (m := _find_containing(pdf_target)):
                market, box_method = m, "pdf_target"
            elif (m := _find_containing(float(bf) + (float(bc) - float(bf)) * 0.6)):
                market, box_method = m, "upper_60pct"
            elif candidates:
                candidates.sort(key=lambda m: float(m["floor_strike"]))
                market = candidates[len(candidates) // 2]
                box_method = "upper_middle"
        if box_method:
            log_event({"type": "BOX_SELECTED", "city": city,
                       "ticker": (market or {}).get("ticker"),
                       "method": box_method,
                       "actual_high": actual_high, "pdf_target": pdf_target,
                       "maxwell_leg": (f"{int(mp_floor)}-{int(mp_cap)}"
                                       if mp_floor is not None and mp_cap is not None else None)})
    shared_selection = select_kalshi_market(decision, kalshi_snapshot, city, actual_high=actual_high)
    if shared_selection.get("market") is not None:
        market = shared_selection["market"]
        candidates = shared_selection.get("candidates") or []
        if shared_selection.get("method") != box_method:
            log_event({"type": "BOX_SELECTED", "city": city,
                       "ticker": market.get("ticker"),
                       "method": shared_selection.get("method"),
                       "actual_high": shared_selection.get("actual_high"),
                       "pdf_target": shared_selection.get("pdf_target"),
                       "maxwell_leg": shared_selection.get("maxwell_leg")})

    if market is None:
        market = kalshi_market_for(kalshi_snapshot, city, bf, bc)
    if not market or market.get("yes_ask_cents") is None:
        log_event({"type": "SKIP_ORDER", "city": city, "reason": "no live Kalshi ask price"})
        return

    # Market-reprice override: if the selected leg's bid has collapsed but another
    # in-box leg is still liquid, the market has moved — use the consensus leg instead.
    # Catches the case where Maxwell's PDF leg was valid at 5 AM but the market
    # repriced to a different leg by entry time (e.g. DC 79-80 → 81-82, Chi 70-71 → 72-73).
    if candidates:
        selected_bid = market.get("yes_bid_cents") or 0
        if selected_bid < KALSHI_MIN_ASK_C:
            best_alt = max(
                (m for m in candidates if m is not market),
                key=lambda m: m.get("yes_bid_cents", 0) or 0,
                default=None,
            )
            if best_alt and (best_alt.get("yes_bid_cents") or 0) >= KALSHI_MIN_ASK_C:
                log_event({"type": "LEG_REPRICE_OVERRIDE", "city": city,
                           "from_ticker": market.get("ticker"),
                           "from_bid_c": selected_bid,
                           "to_ticker": best_alt.get("ticker"),
                           "to_bid_c": best_alt.get("yes_bid_cents")})
                market = best_alt

    market_ask = market.get("yes_ask_cents")
    v7 = decision.get("pdf_v7_confidence") or 0
    # DELETED: the `ev_cents = v7 - market_ask` "anchor". It was dimensionally
    # invalid (a confidence score minus a price) yet was the bot's PRIMARY entry
    # trigger — firing entries (and overriding matrix downgrades) on a fictional
    # number. Entry is now gated on Maxwell's published APPROVED (top of function).
    ev_cents = v7 - market_ask  # retained for telemetry/logging only
    is_anchor = False           # anchor concept removed; kept for downstream log fields

    # PRICE DISCIPLINE: don't chase. If the live ask is materially above Maxwell's
    # published entry price, the edge has decayed (market already priced his read)
    # — skip rather than overpay. Only applies when we have his stated price.
    mp_price = decision.get("momentum_primary_price_c")
    if mp_price is not None and market_ask is not None and market_ask > mp_price + PRICE_TOLERANCE_C:
        log_event({"type": "SKIP_ORDER", "city": city, "ticker": market.get("ticker"),
                   "reason": f"ask {market_ask}¢ > Maxwell entry {mp_price}¢ + {PRICE_TOLERANCE_C}¢ tol — edge decayed"})
        return

    # ----- HARD GATE: Maxwell's own mid-day overrides -----
    overrides = load_json(today_dir() / "maxwell-overrides.json") or {}
    global_alerts = overrides.get("global_alerts") or []
    for alert in global_alerts:
        if alert.get("type") in ("PAUSE_TRADING", "RESCAN_INCOMING"):
            log_event({"type": "SKIP_ORDER", "city": city,
                       "reason": f"Maxwell global alert: {alert.get('type')} — {alert.get('message_excerpt','')[:80]}"})
            return
    city_overrides = (overrides.get("per_city") or {}).get(city) or []
    for ov in city_overrides:
        if ov.get("type") in ("SKIP", "EXIT_NOW"):
            log_event({"type": "SKIP_ORDER", "city": city,
                       "reason": f"Maxwell override for {city}: {ov.get('type')} — {ov.get('reason','')[:80]}"})
            return

    # ----- HARD price-sanity gates (apply to anchors too — dead markets are dead) -----
    if market_ask < KALSHI_MIN_ASK_C:
        log_event({"type": "SKIP_ORDER", "city": city, "ticker": market.get("ticker"),
                   "reason": f"Kalshi ask={market_ask}¢ < {KALSHI_MIN_ASK_C}¢ — dead/resolved market"})
        return
    if market_ask > KALSHI_MAX_ASK_C:
        log_event({"type": "SKIP_ORDER", "city": city, "ticker": market.get("ticker"),
                   "reason": f"Kalshi ask={market_ask}¢ > {KALSHI_MAX_ASK_C}¢ — no edge left"})
        return

    # ----- SANITY GATES (always applied; the anchor-bypass was removed) -----
    # These no longer DECIDE entries — Maxwell's APPROVED does. They remain as
    # safety vetoes against setups that are clearly bad by the time we'd enter
    # (sources blown apart, box already overshot/dead, no profit possible).
    if cons.get("spread_f") is not None and cons["spread_f"] > 3:
        log_event({"type": "SKIP_ORDER", "city": city,
                   "reason": f"sources disagree on actual high (spread {cons['spread_f']}°F)"})
        return
    # Only enforce "below floor" rejection if peak heating is past. Morning
    # actual being below the box is normal — temps haven't risen yet.
    sob = city_data.get("station_obs") or {}
    peak = sob.get("peak_so_far_f")
    current = sob.get("temp_f")
    hourly = city_data.get("nws_hourly_next_6h") or {}
    next_6h_max = hourly.get("next_6h_max_f")
    peak_past = (peak is not None and current is not None and current < peak - 2
                 and (next_6h_max is None or next_6h_max <= peak))

    if actual_high is not None and bf is not None and bc is not None:
        if actual_high > bc + 2:
            log_event({"type": "SKIP_ORDER", "city": city,
                       "reason": f"consensus {actual_high}°F is >2°F above box ceiling {bc}°F (overshot)"})
            return
        if actual_high < bf - 2 and peak_past:
            log_event({"type": "SKIP_ORDER", "city": city,
                       "reason": f"consensus {actual_high}°F is >2°F below box floor {bf}°F AND peak past"})
            return
    if pmargin is not None and pmargin <= 0:
        log_event({"type": "SKIP_ORDER", "city": city,
                   "reason": f"Pavlov MARGIN={pmargin}¢ — no profit possible"})
        return
    if pcost is not None and pcost >= 99:
        log_event({"type": "SKIP_ORDER", "city": city,
                   "reason": f"Pavlov BOX COST={pcost}¢ — no edge"})
        return

    ticker = market["ticker"]
    if already_traded_today(ticker):
        log_event({"type": "SKIP_ORDER", "city": city, "ticker": ticker, "reason": "already traded today"})
        return
    if city_pair_complete_today(city):
        log_event({"type": "SKIP_ORDER", "city": city, "ticker": ticker,
                   "reason": "city pair already complete today — 2 legs placed"})
        return

    # Sizing
    size_dollars = float(decision.get("size_dollars") or 0)
    if size_dollars <= 0:
        log_event({"type": "SKIP_ORDER", "city": city, "ticker": ticker, "reason": "size_dollars <= 0"})
        return
    if size_dollars > PER_POSITION_MAX_DOLLARS:
        log_event({"type": "CAP_SIZE", "city": city, "ticker": ticker,
                   "from": size_dollars, "to": PER_POSITION_MAX_DOLLARS})
        size_dollars = PER_POSITION_MAX_DOLLARS

    # Deposit-soak cap: if user deposited cash <24h ago, restrict sizing to
    # what the old balance could afford. Prevents bot from immediately
    # deploying fresh deposit at max sizing before user can validate state.
    try:
        from balance_tracker import soak_active
        soak_on, soak_info = soak_active()
        if soak_on:
            soak_cap = max(1.0, PER_POSITION_MAX_DOLLARS / 2)  # conservative halved cap during soak
            if size_dollars > soak_cap:
                log_event({"type": "SOAK_CAP", "city": city, "ticker": ticker,
                           "from": size_dollars, "to": soak_cap,
                           "soak_expires": (soak_info or {}).get("expires_at")})
                size_dollars = soak_cap
    except Exception:
        pass  # balance_tracker not available — fall through

    yes_price = int(market["yes_ask_cents"])
    if yes_price <= 0 or yes_price >= 99:
        log_event({"type": "SKIP_ORDER", "city": city, "ticker": ticker,
                   "reason": f"yes_ask={yes_price}¢ — no edge"})
        return

    # ----- Pair detection (Maxwell-style: primary 70% + secondary 30%) -----
    # Secondary = next box UP from primary, still inside Maxwell's range.
    # If primary is B87.5 (87-88°F) and Maxwell's range is 87-90, secondary = B88.5.
    # Skip secondary if: not available, already traded, or secondary ask = 0/99.
    secondary_market = None
    primary_cap = market.get("cap_strike")
    if primary_cap is not None and bc is not None and candidates:
        for m in candidates:
            m_floor = m.get("floor_strike")
            m_cap = m.get("cap_strike")
            if (m_floor is not None and m_cap is not None
                    and float(m_floor) == float(primary_cap)
                    and float(m_cap) <= float(bc)
                    and not already_traded_today(m["ticker"])):
                sec_ask = int(m.get("yes_ask_cents") or 0)
                if 0 < sec_ask < 99:
                    secondary_market = m
                    break

    pair_mode = secondary_market is not None
    primary_size = size_dollars * 0.70 if pair_mode else size_dollars
    secondary_size = size_dollars * 0.30 if pair_mode else 0.0

    count = int(primary_size * 100 // yes_price)
    if count <= 0:
        log_event({"type": "SKIP_ORDER", "city": city, "ticker": ticker,
                   "reason": f"size ${primary_size:.2f} at {yes_price}¢ rounds to 0 contracts"})
        return

    secondary_plan = None
    if pair_mode:
        sec_price = int(secondary_market["yes_ask_cents"])
        sec_count = int(secondary_size * 100 // sec_price)
        if sec_count > 0:
            secondary_plan = (secondary_market["ticker"], sec_price, sec_count)

    projected_legs = [(ticker, yes_price, count)]
    if secondary_plan:
        projected_legs.append(secondary_plan)
    projected_cost = sum((leg_count * leg_price) / 100.0
                         for _, leg_price, leg_count in projected_legs)
    projected_fee_buffer = PROJECTED_FEE_BUFFER_DOLLARS * len(projected_legs)
    projected_worst_case_pl = (
        worst_case_pl if worst_case_pl is not None else realized_pl
    ) - projected_cost - projected_fee_buffer

    # Pre-trade kill check must include the proposed new order exposure. The
    # old check only looked at existing realized/open loss, so a new buy could
    # push the day through the cap before the next tick noticed.
    blocked, why = kill_switch_active(realized_pl, projected_worst_case_pl, daily_max_loss)
    if blocked:
        log_event({"type": "KILL_BLOCKED", "city": city, "ticker": ticker,
                   "reason": why,
                   "projected_cost_dollars": round(projected_cost, 2),
                   "projected_fee_buffer_dollars": round(projected_fee_buffer, 2),
                   "projected_worst_case_pl": round(projected_worst_case_pl, 2)})
        return

    # Orderbook liquidity check — warn on thin/wide markets before entry
    try:
        from orderbook_check import check as ob_check
        ob = ob_check(client, ticker, yes_price, count, city)
        if ob.get("warnings"):
            log_event({"type": "WARN_THIN_BOOK", "city": city, "ticker": ticker,
                       "spread_c": ob.get("spread_c"),
                       "depth_within_5c": ob.get("depth_within_5c"),
                       "warnings": ob.get("warnings")})
    except Exception:
        pass  # orderbook check is non-blocking

    def _place_leg(leg_ticker: str, leg_price: int, leg_count: int,
                   leg_tag: str) -> bool:
        order_body = {
            "ticker": leg_ticker,
            "client_order_id": str(uuid.uuid4()),
            "side": "yes",
            "type": "limit",
            "action": "buy",
            "yes_price": leg_price,
            "count": leg_count,
            "post_only": False,
        }
        if DRY_RUN:
            log_event({
                "type": "DRY_RUN_ORDER",
                "city": city,
                "ticker": leg_ticker,
                "pair_leg": leg_tag,
                "matrix_action": action,
                "v7": v7,
                "v7_source": decision.get("v7_source", "pdf_v7"),
                "anchor_ev": ev_cents,
                "is_anchor": is_anchor,
                "would_place": order_body,
                "current_realized_pl": realized_pl,
            })
            return True
        log_event({"type": "ORDER_ATTEMPT", "city": city, "ticker": leg_ticker,
                   "pair_leg": leg_tag, "order": order_body})
        resp = client.place_order(order_body)
        if not resp:
            log_event({"type": "ORDER_FAILED", "city": city, "ticker": leg_ticker,
                       "pair_leg": leg_tag})
            return False
        log_event({
            "type": "ORDER_PLACED",
            "city": city,
            "ticker": leg_ticker,
            "pair_leg": leg_tag,
            "order_id": (resp.get("order") or {}).get("order_id"),
            "matrix_action": action,
            "v7": v7,
            "v7_source": decision.get("v7_source", "pdf_v7"),
            "anchor_ev": ev_cents,
            "is_anchor": is_anchor,
            "response": resp,
        })
        try:
            from notify import send
            send(f"🟢 BOUGHT {city} {leg_ticker.split('-')[-1]} @ {leg_price}¢ ×{leg_count}  (Maxwell APPROVED)")
        except Exception:
            pass
        return True

    primary_ok = _place_leg(ticker, yes_price, count, "primary")

    if secondary_plan and primary_ok:
        sec_ticker, sec_price, sec_count = secondary_plan
        log_event({"type": "PAIR_SECONDARY", "city": city,
                   "primary": ticker, "secondary": sec_ticker,
                   "primary_pct": 70, "secondary_pct": 30})
        _place_leg(sec_ticker, sec_price, sec_count, "secondary")


def log_fill_outcomes(client: KalshiClient) -> None:
    """For every ORDER_PLACED / ARB_PLACED today without a FILL_OUTCOME, fetch
    its terminal status from Kalshi and emit a FILL_OUTCOME event. Lets us
    measure real fill rate vs the limit-only race condition."""
    log_path = today_dir() / ORDERS_LOG_NAME
    if not log_path.exists():
        return
    placed: dict[str, dict] = {}
    has_outcome: set[str] = set()
    for line in log_path.read_text(encoding="utf-8").splitlines():
        try:
            ev = json.loads(line)
        except Exception:
            continue
        t = ev.get("type")
        oid = ev.get("order_id") or ((ev.get("response") or {}).get("order") or {}).get("order_id")
        if t in ("ORDER_PLACED", "ARB_PLACED") and oid:
            placed[oid] = ev
        elif t == "FILL_OUTCOME" and oid:
            has_outcome.add(oid)

    pending = [(oid, ev) for oid, ev in placed.items() if oid not in has_outcome]
    if not pending:
        return

    # Build a map of every order today via two cheap calls
    by_id: dict[str, dict] = {}
    for status in ("resting", "executed", "canceled"):
        try:
            resp = client.get_orders(status=status, limit=200)
        except Exception as e:
            log_event({"type": "FILL_CHECK_ERROR", "status": status, "error": str(e)[:120]})
            continue
        for o in (resp or {}).get("orders") or []:
            oid = o.get("order_id")
            if oid:
                by_id[oid] = o

    def _count_field(order: dict, *names: str) -> int:
        for name in names:
            val = order.get(name)
            if val is None:
                continue
            try:
                return int(float(val))
            except Exception:
                continue
        return 0

    def _price_cents(order: dict, *names: str) -> int | None:
        for name in names:
            val = order.get(name)
            if val is None:
                continue
            try:
                price = float(val)
                if name.endswith("_dollars"):
                    price *= 100
                return int(round(price))
            except Exception:
                continue
        return None

    for oid, placed_ev in pending:
        o = by_id.get(oid)
        if not o:
            # Not visible yet — leave for next tick to retry
            continue
        requested = _count_field(o, "initial_count_fp", "count", "requested_count")
        filled = _count_field(o, "fill_count_fp", "filled_quantity", "fill_count")
        remaining = _count_field(o, "remaining_count_fp", "remaining_count")
        status = o.get("status")
        placed_order = (placed_ev.get("order")
                        or ((placed_ev.get("response") or {}).get("order") or {}))
        limit_c = _price_cents(placed_order, "yes_price", "yes_price_dollars")
        actual_price_c = _price_cents(o, "yes_price", "yes_price_dollars")
        ticker = o.get("ticker") or placed_ev.get("ticker")
        log_event({
            "type": "FILL_OUTCOME",
            "order_id": oid,
            "ticker": ticker,
            "status": status,
            "limit_c": limit_c,
            "actual_price_c": actual_price_c,
            "requested": requested,
            "filled": filled,
            "remaining": remaining,
            "fill_rate": (filled / requested) if requested else None,
            "is_arb": placed_ev.get("type") == "ARB_PLACED",
        })


def cancel_stale_buys(client: KalshiClient, kalshi_snapshot: dict) -> None:
    """Cancel resting orders that have gone stale.

    - BUY: limit price ≥5¢ below current ask → market moved away upward, kill it.
    - SELL: current bid ≥10¢ below our limit → market crashed past our sell,
      this order will never fill AND it hides the position from check_exits
      (Kalshi nets position_fp against resting sells, so the exit loop can't
      see the contracts and can't hard-stop). Cancel so check_exits can
      re-price into the new bid next tick.

    The wider 10¢ gap on the sell side prevents nuking legitimate take-profit
    targets (e.g. sell @ 90¢ with bid @ 85¢ stays).
    """
    orders = client.get_orders(status="resting")
    if not orders:
        return
    by_ticker = (kalshi_snapshot.get("by_ticker") or {})
    for o in orders.get("orders") or []:
        action = o.get("action")
        ticker = o.get("ticker")
        oid = o.get("order_id")
        if not ticker or not oid:
            continue
        # Limit price field varies by endpoint version
        try:
            limit = int((o.get("yes_price")
                         or (float(o.get("yes_price_dollars") or 0) * 100)
                         or 0))
        except Exception:
            limit = 0
        if limit == 0:
            continue
        km = by_ticker.get(ticker) or {}
        current_ask = km.get("yes_ask_cents")
        current_bid = km.get("yes_bid_cents")

        stale = False
        reason = ""
        if action == "buy" and current_ask is not None and current_ask > limit + 5:
            stale = True
            reason = (f"resting BUY limit {limit}¢ vs current ask {current_ask}¢ — "
                      f"market moved >5¢ away; will retry at new ask next tick")
        elif action == "sell" and current_bid is not None and current_bid <= limit - 10:
            stale = True
            reason = (f"resting SELL limit {limit}¢ vs current bid {current_bid}¢ — "
                      f"market crashed >10¢ below; cancel so check_exits can "
                      f"re-price hard-stop into live bid")

        if not stale:
            continue
        log_event({"type": "CANCEL_STALE", "ticker": ticker, "action": action, "reason": reason})
        try:
            client.cancel_order(oid)
        except Exception as e:
            log_event({"type": "CANCEL_FAILED", "ticker": ticker, "error": str(e)[:120]})


def our_open_tickers() -> dict[str, dict]:
    """Return {ticker: last_event} for tickers we ENTERED today via live_trader
    that have NOT yet had a confirmed exit sell placed.

    Includes both regular ORDER_PLACED (Maxwell plays) and ARB_PLACED (arbs).
    Tags each with `is_arb` so exits can apply tighter stops to arbs.

    Removes tickers where EXIT_PLACED / FAST_EXIT_PLACED was logged — a sell
    is already in flight so check_exits should not place a second one.
    If that exit sell is subsequently cancel-staled and the position re-enters
    (new ORDER_PLACED), it will be re-added by the ORDER_PLACED branch below."""
    log_path = today_dir() / ORDERS_LOG_NAME
    if not log_path.exists():
        return {}
    ours: dict[str, dict] = {}
    for line in log_path.read_text(encoding="utf-8").splitlines():
        try:
            ev = json.loads(line)
        except Exception:
            continue
        t = ev.get("type")
        ticker = ev.get("ticker")
        if not ticker:
            continue
        if t in ("ORDER_PLACED", "ARB_PLACED"):
            ev_copy = dict(ev)
            ev_copy["is_arb"] = (t == "ARB_PLACED")
            ours[ticker] = ev_copy
        elif t in ("EXIT_PLACED", "FAST_EXIT_PLACED"):
            # Exit sell confirmed placed — remove until a new ORDER_PLACED re-adds it
            ours.pop(ticker, None)
        elif t == "CANCEL_STALE" and ev.get("action") == "buy":
            # Cancelled resting BUY — never got a fill, no position exists
            ours.pop(ticker, None)
        elif t == "ORDER_FAILED":
            ours.pop(ticker, None)
        elif t == "FILL_OUTCOME" and (ev.get("filled") or 0) == 0:
            if ev.get("status") in ("canceled", "cancelled"):
                ours.pop(ticker, None)
    return ours


def _try_acquire_exit_lock(ticker: str) -> bool:
    """Attempt to claim a per-ticker exit lock file. Returns True if acquired.

    Prevents fast_stop_check and live_trader from both placing a sell order in
    the same narrow window. Not perfectly atomic, but the consequence of a rare
    miss is a failed duplicate order (Kalshi rejects it), not data loss.
    Lock expires after 3 minutes — covers any pipeline tick + network round-trip.
    """
    lock_path = today_dir() / f"{ticker}.exit-lock"
    if lock_path.exists():
        age_s = datetime.now().timestamp() - lock_path.stat().st_mtime
        if age_s < 180:
            return False
    try:
        lock_path.write_text(datetime.now().isoformat(), encoding="utf-8")
    except Exception:
        pass  # if write fails, proceed — non-blocking
    return True


def peak_ask_seen(ticker: str) -> int | None:
    """Highest yes_ask we've ever logged for this ticker today.
    Read from kalshi-history.jsonl (appended every pipeline tick)."""
    history_path = today_dir() / "kalshi-history.jsonl"
    if not history_path.exists():
        return None
    peak = None
    for line in history_path.read_text(encoding="utf-8").splitlines():
        try:
            rec = json.loads(line)
        except Exception:
            continue
        if rec.get("ticker") != ticker:
            continue
        ask = rec.get("yes_ask_cents")
        if ask is None:
            continue
        if peak is None or ask > peak:
            peak = ask
    return peak


def _parse_playbook_time(time_str: str) -> int | None:
    """Parse '10 AM CDT', '2 PM PDT', 'Anytime' → bot-local hour (PDT).
    Returns None for 'Anytime' (always-check) or unparseable."""
    if not time_str:
        return None
    s = time_str.strip().upper()
    if "ANYTIME" in s:
        return -1  # sentinel: always check
    import re
    m = re.match(r"(\d{1,2})\s*(AM|PM)\s*(\w+)?", s)
    if not m:
        return None
    hr = int(m.group(1))
    if m.group(2) == "PM" and hr != 12:
        hr += 12
    elif m.group(2) == "AM" and hr == 12:
        hr = 0
    tz = (m.group(3) or "").strip()
    tz_offsets = {"EDT": 3, "EST": 2, "CDT": 2, "CST": 1,
                  "MDT": 1, "MST": 0, "PDT": 0, "PST": -1}
    offset = tz_offsets.get(tz, 0)
    return (hr - offset) % 24  # convert to PDT


def _check_playbook_exit(playbook: list[dict], city: str, fc: dict, fill_price_c: int,
                         current_bid: int | None, current_ask: int | None,
                         box_floor_f: float | None, box_ceiling_f: float | None) -> str | None:
    """Walk Maxwell's exit playbook. Return exit reason string if any row triggers, else None.

    Only fires on EXIT/SELL actions. 'Hold' / 'Enter' actions are informational only.
    """
    if not playbook:
        return None
    from datetime import datetime as _dt
    now_hr = _dt.now().hour
    obs = ((fc.get("cities") or {}).get(city) or {}).get("station_obs") or {}
    current_temp = obs.get("temp_f")
    peak = obs.get("peak_so_far_f")

    for row in playbook:
        action = (row.get("action") or "").upper()
        if not any(k in action for k in ("EXIT", "SELL")):
            continue  # informational row (Hold / Enter / Lower leg hit zone)

        time_str = row.get("time") or ""
        target_hr = _parse_playbook_time(time_str)
        if target_hr is None:
            continue  # unparseable time, skip
        if target_hr != -1 and now_hr < target_hr:
            continue  # too early — wait until at least this hour

        # Parse condition — look for temp range like "66-67F" or "KMSP >= 59F"
        # CRITICAL 5/25 fix: previous default was condition_met=True (fired if
        # condition unparseable). Chicago killed −$0.12 at 06:17 AM because
        # "Anytime KORD exceeds 85F → SELL" parsed as "always met" → fired
        # immediately. New default: condition_met=False (only fire if we can
        # explicitly verify the numeric condition is true).
        cond_str = row.get("condition") or ""
        cond_upper = cond_str.upper()
        condition_met = False  # SAFE DEFAULT — must explicitly verify
        import re
        # Try range like "66-67F" or "89-90"
        m_range = re.search(r"(\d{2,3})\s*[-–]\s*(\d{2,3})", cond_str)
        # Match >=, ≥, "exceeds", "above", "over", "reaches", "hits", "at or above"
        m_gte = re.search(
            r">=\s*(\d{2,3})|≥\s*(\d{2,3})"
            r"|EXCEEDS\s+(\d{2,3})|ABOVE\s+(\d{2,3})|OVER\s+(\d{2,3})"
            r"|REACHES\s+(\d{2,3})|HITS\s+(\d{2,3})"
            r"|AT\s+OR\s+ABOVE\s+(\d{2,3})|NO\s+LOWER\s+THAN\s+(\d{2,3})",
            cond_upper,
        )
        # Match <=, ≤, "below", "under"
        m_lte = re.search(r"<=\s*(\d{2,3})|≤\s*(\d{2,3})|BELOW\s+(\d{2,3})|UNDER\s+(\d{2,3})", cond_upper)
        if m_range:
            lo, hi = int(m_range.group(1)), int(m_range.group(2))
            temp_to_check = peak if peak is not None else current_temp
            if temp_to_check is not None and lo <= temp_to_check <= hi:
                condition_met = True
        elif m_gte:
            thresh = int(next(g for g in m_gte.groups() if g is not None))
            if peak is not None and peak >= thresh:
                condition_met = True
        elif m_lte:
            thresh = int(next(g for g in m_lte.groups() if g is not None))
            if peak is not None and peak <= thresh:
                condition_met = True
        # Storm/storm-related conditions — bot can't detect, skip
        if "STORM" in cond_upper or "RAIN" in cond_upper:
            continue

        if condition_met:
            return f"Maxwell playbook: {time_str} {cond_str} → {action}"

    return None


def kalshi_ticker_to_city(ticker: str) -> str | None:
    """Map e.g. KXHIGHTOKC-26MAY15-B92.5 → 'OKC' using kalshi_live_prices CITY_TO_SERIES."""
    from kalshi_live_prices import CITY_TO_SERIES
    for city, series in CITY_TO_SERIES.items():
        if ticker.startswith(series + "-"):
            return city
    return None


def check_exits(
    client: KalshiClient,
    decisions: dict,
    kalshi_snapshot: dict,
    forecast: dict,
) -> None:
    """For every position we opened today, exit if matrix flipped to SKIP/HARD_BLOCK
    or if the peak has clearly breached the box boundary."""
    our_tickers = our_open_tickers()
    if not our_tickers:
        return

    matrix_by_city = {p["city"]: p for p in decisions.get("positions") or []}
    pos_resp = client.get_positions()
    positions = (pos_resp or {}).get("market_positions") or []
    open_by_ticker = {p["ticker"]: p for p in positions if (p.get("position_fp") or "0") not in ("0", "0.00")}

    # Skip tickers with active resting sell — exit already in flight.
    # Avoids duplicate sell attempts that fail with insufficient_balance.
    # (Matches the same guard in fast_stop_check.py)
    resting = client.get_orders(status="resting") or {}
    tickers_with_open_sell: set[str] = set()
    for o in resting.get("orders") or []:
        if o.get("action") == "sell" and o.get("ticker"):
            tickers_with_open_sell.add(o["ticker"])

    for ticker, opened_event in our_tickers.items():
        # Verify still actually open on Kalshi
        live_pos = open_by_ticker.get(ticker)
        if not live_pos:
            continue  # already closed/settled

        city = kalshi_ticker_to_city(ticker)
        if not city:
            continue
        # Skip if an exit sell is already resting — avoids duplicate place_order
        # attempts that fail with insufficient_balance.
        if ticker in tickers_with_open_sell:
            continue
        matrix = matrix_by_city.get(city)
        # ORPHAN PROTECTION: if decision_agent dropped this city from positions,
        # we used to `continue` — meaning NO stops fired for the rest of the day.
        # Now we still apply price-based stops (TP, trailing, hard stop) even
        # without matrix context. Reasons 1+2 (matrix-flip, peak breach) need
        # matrix; reasons 3-6 (price stops) don't.
        is_orphan = matrix is None
        if is_orphan:
            matrix = {}  # so .get() calls below don't crash

        # BOX-MISMATCH PROTECTION (5/20 critical fix):
        # decision_agent's LLM can re-extract Maxwell's box differently between
        # runs (e.g., morning 90-93 → afternoon 90-91). If the matrix's current
        # box doesn't cover our held ticker's box, the matrix's verdict applies
        # to a DIFFERENT box than what we hold — don't act on it.
        # Austin 5/16 B91.5 (91-92 box) was killed −$4.90 because matrix flipped
        # on a re-extracted "90-91" box that didn't include our actual ticker.
        ticker_mid = None
        if "-B" in ticker:
            try:
                ticker_mid = float(ticker.rsplit("-B", 1)[1])
            except Exception:
                pass
        matrix_box_covers_ticker = True
        if (ticker_mid is not None
                and not is_orphan
                and matrix.get("box_floor_f") is not None
                and matrix.get("box_ceiling_f") is not None):
            mf = float(matrix["box_floor_f"])
            mc = float(matrix["box_ceiling_f"])
            # Ticker B91.5 covers 91-92 (midpoint 91.5). Matrix box covers if
            # ticker_mid falls between floor-0.5 and ceiling+0.5 inclusive.
            matrix_box_covers_ticker = (mf - 0.5 <= ticker_mid <= mc + 0.5)
            if not matrix_box_covers_ticker:
                log_event({"type": "BOX_MISMATCH", "ticker": ticker, "city": city,
                           "ticker_mid": ticker_mid,
                           "matrix_box": f"{int(mf)}-{int(mc)}",
                           "reason": "matrix re-extracted to a box that doesn't cover our position — ignoring matrix-flip + peak-breach exits"})

        should_exit = False
        reason = None

        # Reason 1: matrix flipped away from ENTER (needs matrix AND matching box)
        # SUPPRESSED 5/25 by ENABLE_MATRIX_FLIP_EXIT toggle. Audit showed 50%
        # false-positive rate — killed Austin 5/16 (−$4.90) and others.
        if (ENABLE_MATRIX_FLIP_EXIT and not is_orphan and matrix_box_covers_ticker
                and matrix.get("action") in ("SKIP", "HARD_BLOCK")):
            should_exit = True
            reason = f"matrix flipped to {matrix['action']}: {matrix.get('hard_block_reason') or 'score below threshold'}"

        # Reason 2: peak breach (needs matrix — floor/ceil come from box)
        # Also gated on matrix_box_covers_ticker — if matrix box ≠ our ticker box,
        # the peak-breach check uses wrong floor/ceil values.
        # Ceiling overshoot fires anytime (temp only goes up — once peak >
        # ceiling+1, day's high is locked above the box).
        # Floor breach: requires peak_past AND time-of-day gate. Morning
        # NWS hourly forecasts can lag, falsely making peak_past=True at
        # 10am when day hasn't heated up. We saw this strand a 52¢ sell
        # on Atlanta the whole day. Cities peak ~14:00-18:00 local; refuse
        # to call "peak past" before 14:00 local unless peak got within
        # 2°F of the floor (so we're not stranding a sell on a clearly-
        # already-dead box).
        if (ENABLE_PEAK_BREACH_EXIT and not should_exit and not is_orphan
                and matrix_box_covers_ticker):
            from datetime import datetime as _dt2
            city_data = forecast.get("cities", {}).get(city, {}) or {}
            obs = city_data.get("station_obs") or {}
            peak = obs.get("peak_so_far_f")
            current_t = obs.get("temp_f")
            hourly = city_data.get("nws_hourly_next_6h") or {}
            next_6h_max = hourly.get("next_6h_max_f")
            local_hour = _dt2.now().hour
            floor = matrix.get("box_floor_f")
            ceil = matrix.get("box_ceiling_f")
            peak_past_raw = (peak is not None and current_t is not None
                             and current_t < peak - 2
                             and (next_6h_max is None or next_6h_max <= peak))
            # Time gate: only trust peak_past after 14:00 local, OR if peak
            # already reached within 2°F of the floor (gives us a real
            # "approached the box and fell back" signal).
            peak_in_range = (peak is not None and floor is not None
                             and peak >= floor - 2)
            peak_past = peak_past_raw and (local_hour >= 14 or peak_in_range)
            if peak is not None and ceil is not None and peak >= ceil + 1:
                should_exit, reason = True, f"peak {peak}°F broke ceiling {ceil}°F by ≥1°F (overshot)"
            elif (peak is not None and floor is not None
                  and peak <= floor - 1 and peak_past):
                should_exit, reason = True, f"peak {peak}°F below floor {floor}°F AND peak past — won't reach"

        km = (kalshi_snapshot.get("by_ticker") or {}).get(ticker) or {}
        current_ask = km.get("yes_ask_cents")
        current_bid = km.get("yes_bid_cents")
        # For DOWNSIDE stops use the BID — that's what we can actually sell for.
        # Using ask overstates recoverable value when spreads widen (saw this
        # on Atlanta where ask was 30 but bid was 5; mid-based stop saw "30"
        # and didn't fire urgently). Fall back to ask only if bid is missing.
        # Take-profit (upside) keeps using ask because it's the market's
        # buying-side conviction.
        exit_price = current_bid if current_bid is not None else current_ask

        # Compute fill price for stops.
        # Kalshi's order-creation response includes yes_price (cents, integer) and
        # yes_price_dollars (float), but yes_price_dollars can be null/absent for
        # resting limit orders depending on API version. Fall back to yes_price
        # (cents) so hard-stop and arb-stop guards don't silently disable themselves.
        fill_event_response = (opened_event.get("response") or {}).get("order") or {}
        try:
            fill_price = float(fill_event_response.get("yes_price_dollars") or 0) * 100
            if fill_price <= 0:
                yp = fill_event_response.get("yes_price")
                if yp:
                    fill_price = float(yp)
        except Exception:
            fill_price = 0

        # Reason 3: take-profit (uses ask — upside signal)
        if not should_exit and current_ask is not None and current_ask >= TAKE_PROFIT_ASK_C:
            should_exit, reason = True, f"take-profit: yes_ask={current_ask}¢ ≥ {TAKE_PROFIT_ASK_C}¢"

        # Reason 7: Maxwell's exit playbook (5/21 — auto-execution wired)
        # Each pick has Maxwell's per-pick hourly EXIT instructions extracted by LLM.
        # Fires when:
        #   - time-of-day matches a playbook row, AND
        #   - condition matches (temp range / threshold), AND
        #   - action contains EXIT or SELL
        # Skips: Hold / Enter / Lower-leg-hit-zone (informational) rows.
        # Skips: storm/radar conditions (we don't have storm data).
        if not should_exit and not is_orphan:
            playbook = matrix.get("exit_playbook") or []
            playbook_reason = _check_playbook_exit(
                playbook, city, forecast, int(fill_price), current_bid, current_ask,
                matrix.get("box_floor_f"),
                matrix.get("box_ceiling_f"),
            )
            if playbook_reason:
                should_exit, reason = True, playbook_reason

        # Reason 4: trailing stop — uses tighter of (peak - 15¢) OR (peak × 0.7).
        # Switched to exit_price (bid) so trailing stop fires on what we can
        # actually sell at, not the ask we'll never see.
        # Late-day guard: after 16:00 local, suppress trailing stops. Markets
        # are minutes from settlement and a temporary dip will reverse with
        # close. We've seen Maxwell's winners get churned out at 15:55.
        if ENABLE_TRAILING_STOP and not should_exit and exit_price is not None:
            from datetime import datetime as _dt
            late_day = _dt.now().hour >= 16
            peak = peak_ask_seen(ticker)
            if not late_day and peak is not None and peak > 0:
                trail_floor = max(peak - TRAILING_GAP_C, peak * (1 - TRAILING_STOP_PCT))
                if exit_price <= trail_floor and peak >= fill_price + TRAILING_MIN_PROFIT_C:
                    should_exit, reason = True, (
                        f"trailing stop: bid {exit_price}¢ ≤ {int(trail_floor)}¢ "
                        f"(peak ask was {peak}¢, fill {int(fill_price)}¢)"
                    )

        # Reason 5: hard price floor — absolute stop loss at 50% of fill.
        # Uses bid (what we can actually sell at), not ask.
        if not should_exit and exit_price is not None and fill_price > 0:
            if exit_price <= fill_price * HARD_PRICE_FLOOR_PCT:
                should_exit, reason = True, (
                    f"hard stop: bid {exit_price}¢ ≤ {int(HARD_PRICE_FLOOR_PCT*100)}% "
                    f"of fill {int(fill_price)}¢"
                )

        # Reason 6: TIGHT arb stop — for late-day arbs only.
        # Arbs are 85-95¢ bets on "consensus is locked". If bid moves DOWN
        # ≥3¢ from fill, our thesis is degrading — exit fast with tiny loss
        # instead of waiting for full settlement to zero.
        if (not should_exit
                and opened_event.get("is_arb")
                and exit_price is not None
                and fill_price > 0
                and exit_price <= fill_price - 3):
            should_exit, reason = True, (
                f"arb thesis stop: bid {exit_price}¢ ≤ fill {int(fill_price)}¢ − 3¢"
            )

        if not should_exit:
            continue

        # Find current Kalshi bid to sell into. For orphan positions matrix
        # is {} so kalshi_market_for returns None — that's fine, we fall
        # back to the raw by_ticker snapshot.
        from paper_watcher import kalshi_market_for
        market = None
        if not is_orphan:
            market = kalshi_market_for(kalshi_snapshot, city,
                                       matrix.get("box_floor_f"), matrix.get("box_ceiling_f"))
        # Ensure it's the same ticker we hold; fall back to direct lookup
        if not market or market.get("ticker") != ticker:
            market = (kalshi_snapshot.get("by_ticker") or {}).get(ticker)
        if not market:
            log_event({"type": "EXIT_SKIP", "ticker": ticker, "reason": "no live market data"})
            continue

        bid = market.get("yes_bid_cents")
        # If bid is None or 0, try 1¢ — Kalshi will fill if anyone is buying at all.
        # Better to recover 1¢ × N contracts than $0 by holding to expiration.
        sell_price = bid if (bid is not None and bid > 0) else 1
        if sell_price > 99:
            sell_price = 99
        log_event({"type": "EXIT_PRICING", "ticker": ticker,
                   "yes_bid": bid, "sell_price": sell_price})

        # We need the number of contracts we hold
        held_fp = float(live_pos.get("position_fp") or 0)
        count = int(abs(held_fp))
        if count <= 0:
            continue

        order_body = {
            "ticker": ticker,
            "client_order_id": str(uuid.uuid4()),
            "side": "yes",
            "type": "limit",
            "action": "sell",
            "yes_price": int(sell_price),
            "count": count,
            "post_only": False,
            "reduce_only": True,
            "sell_position_floor": 0,
        }

        if DRY_RUN:
            log_event({
                "type": "DRY_RUN_EXIT",
                "ticker": ticker,
                "city": city,
                "reason": reason,
                "would_place": order_body,
            })
            continue

        if not _try_acquire_exit_lock(ticker):
            log_event({"type": "EXIT_LOCK_SKIP", "ticker": ticker,
                       "reason": "exit lock held — fast_stop or concurrent tick already placed sell"})
            continue

        log_event({"type": "EXIT_ATTEMPT", "ticker": ticker, "city": city, "reason": reason,
                   "orphan": is_orphan, "order": order_body})
        resp = client.place_order(order_body)
        if not resp:
            log_event({"type": "EXIT_FAILED", "ticker": ticker, "reason": reason})
            continue
        log_event({
            "type": "EXIT_PLACED",
            "ticker": ticker,
            "city": city,
            "reason": reason,
            "order_id": (resp.get("order") or {}).get("order_id"),
            "response": resp,
        })
        try:
            from notify import send
            send(f"🔴 EXITED {city} {ticker.split('-')[-1]} @ {order_body.get('yes_price')}¢ — {reason}")
        except Exception:
            pass


def main() -> int:
    decisions = load_json(today_dir() / "decisions.json")
    forecast = load_json(today_dir() / "forecast-check.json")
    kalshi_snapshot = load_json(today_dir() / "kalshi-prices.json")
    if not decisions or not forecast or not kalshi_snapshot:
        print("[skip] missing decisions / forecast / kalshi snapshot for today")
        return 0

    client = KalshiClient()
    bal = client.get_balance()
    if not bal:
        print("[error] could not fetch balance — aborting")
        return 2

    cash_dollars = float(bal.get("balance", 0)) / 100.0
    realized_pl, worst_case_pl = todays_pl_full(client)

    # BALANCE-RELATIVE daily-loss cap (audit fix): never let the cap exceed the
    # live bankroll. cap = min(static cap, 40% of cash), floored at $1. This
    # also indirectly bounds gross exposure — worst_case (realized + open cost)
    # tripping the cap blocks further correlated entries before they exceed cash.
    effective_max_loss = max(1.0, min(DAILY_MAX_LOSS_DOLLARS, round(cash_dollars * 0.40, 2)))

    log_event({
        "type": "RUN_START",
        "dry_run": DRY_RUN,
        "entries_disabled": DISABLE_NEW_ENTRIES,
        "balance_dollars": cash_dollars,
        "realized_pl_today_dollars": realized_pl,
        "daily_max_loss_effective": effective_max_loss,
        "decisions_count": len(decisions.get("positions") or []),
    })

    blocked, why = kill_switch_active(realized_pl, worst_case_pl, effective_max_loss)
    if blocked:
        log_event({"type": "KILL_ACTIVE_PARTIAL", "reason": why,
                   "note": "blocking new entries; still running exits + stale cancels so open positions can stop out"})
        # CRITICAL FIX (5/20): kill_switch USED to return 0 here, blocking
        # check_exits entirely. That meant Minneapolis (and any other open
        # position) couldn't hard-stop when kill was active. Result: stops
        # never fired on losing positions, worst_case bled further.
        # New behavior: still run cancel_stale_buys + check_exits so existing
        # positions can exit cleanly. Block only new entries.
        log_fill_outcomes(client)
        cancel_stale_buys(client, kalshi_snapshot)
        check_exits(client, decisions, kalshi_snapshot, forecast)
        log_event({"type": "RUN_END"})
        return 0

    # 0a) Log terminal status of every order placed today (fill telemetry).
    #     Without this we can't measure whether limit-only orders are missing fills.
    log_fill_outcomes(client)

    # 0b) Cancel resting orders that have gone stale.
    #    - BUYs whose limit is below current ask (market ran past us upward)
    #    - SELLs whose limit is well above current bid (market crashed past us)
    #    The sell case is critical: a stale 52¢ sell while market is at 8¢
    #    hides the position from check_exits and blocks hard-stop entirely.
    cancel_stale_buys(client, kalshi_snapshot)

    # 1) Exits first — close anything where matrix flipped or box broke
    check_exits(client, decisions, kalshi_snapshot, forecast)

    # 2) Then new entries, unless the pipeline is in a degraded mode.
    if DISABLE_NEW_ENTRIES:
        log_event({"type": "ENTRIES_DISABLED",
                   "reason": "PURPLE_SALMON_DISABLE_ENTRIES=1"})
    else:
        for d in decisions.get("positions") or []:
            place_one_entry(client, d, forecast, kalshi_snapshot, realized_pl, worst_case_pl,
                            daily_max_loss=effective_max_loss)

    log_event({"type": "RUN_END"})
    return 0


if __name__ == "__main__":
    sys.exit(main())
