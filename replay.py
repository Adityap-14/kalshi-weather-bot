"""Day-replay backtester.

Replay the bot's logic on a historical day with optional parameter overrides.
Compare alternative strategies (different stop thresholds, anchor EV cutoffs,
pre-trigger on/off) against what actually happened.

Usage:
  python replay.py 2026-05-18                          # default params
  python replay.py 2026-05-18 --hard-stop-pct 0.60     # tighter hard stop
  python replay.py 2026-05-18 --no-pre-trigger         # disable pre-trigger
  python replay.py 2026-05-18 --anchor-ev 40           # raise anchor threshold
  python replay.py 2026-05-19 --no-kill                # ignore kill switch

Inputs read:
  decisions.json         — Maxwell picks + matrix actions for the day
  kalshi-history.jsonl   — price tape per ticker per pipeline tick
  forecast-history.jsonl — temp obs per city per tick (peak_so_far, current)
  Kalshi v1/events       — settlement values

Outputs:
  backtest-{date}.md     — human-readable timeline
  backtest-{date}.json   — structured P&L per pick + parameter set

Caveats:
- Bid/ask only at pipeline-tick granularity (~12-15 min). Real intraday spikes
  may be missed. Backtest is slightly OPTIMISTIC vs actual fill slippage.
- Does NOT model: trailing stop precisely, partial fills, fees beyond 1¢, arb
  routine/recycle logic, slack mid-day overrides, A6 (treated as part of
  matrix score).
- Strategy comparisons are RELATIVE (good for "is change X better than Y?")
  not ABSOLUTE (won't predict exact future P&L).
"""
from __future__ import annotations

import argparse
import json
import re
from dataclasses import dataclass, field
from datetime import date as _date
from pathlib import Path

import requests

REPORTS = Path(r"C:\Reports\PurpleSalmon")

# Single source of truth: pull the live bot's actual config so a default replay
# run mirrors production exactly and tracks any future config change. Override
# per-run via CLI flags to sweep alternatives.
from live_trader import (  # noqa: E402
    ENABLE_MATRIX_FLIP_EXIT as LIVE_ENABLE_MATRIX_FLIP,
    ENABLE_PEAK_BREACH_EXIT as LIVE_ENABLE_PEAK_BREACH,
    ENABLE_TRAILING_STOP as LIVE_ENABLE_TRAILING,
    HARD_PRICE_FLOOR_PCT as LIVE_HARD_STOP_PCT,
    KALSHI_MAX_ASK_C as LIVE_MAX_ASK_C,
    KALSHI_MIN_ASK_C as LIVE_MIN_ASK_C,
    TAKE_PROFIT_ASK_C as LIVE_TAKE_PROFIT_C,
    TRAILING_GAP_C as LIVE_TRAIL_GAP_C,
    TRAILING_MIN_PROFIT_C as LIVE_TRAIL_MIN_PROFIT_C,
    TRAILING_STOP_PCT as LIVE_TRAIL_STOP_PCT,
)

# Default parameters — sourced from live_trader.py above
DEFAULT_HARD_STOP_PCT = LIVE_HARD_STOP_PCT
DEFAULT_ANCHOR_EV = 30
DEFAULT_TAKE_PROFIT_C = LIVE_TAKE_PROFIT_C
DEFAULT_TRAIL_GAP_C = LIVE_TRAIL_GAP_C
DEFAULT_PER_POSITION_MAX_DOLLARS = 2.0
DEFAULT_DAILY_MAX_LOSS = 5.0


@dataclass
class Params:
    hard_stop_pct: float = DEFAULT_HARD_STOP_PCT
    anchor_ev: int = DEFAULT_ANCHOR_EV
    tiered_stops: bool = False  # tier-based hard stop overrides hard_stop_pct
    take_profit_c: int = DEFAULT_TAKE_PROFIT_C
    trail_gap_c: int = DEFAULT_TRAIL_GAP_C
    per_position_max: float = DEFAULT_PER_POSITION_MAX_DOLLARS
    daily_max_loss: float = DEFAULT_DAILY_MAX_LOSS
    pre_trigger: bool = True
    kill_enabled: bool = True
    starting_cash: float = 7.35
    # Exit toggles — default to live config so the default run is faithful.
    enable_matrix_flip: bool = LIVE_ENABLE_MATRIX_FLIP
    enable_trailing: bool = LIVE_ENABLE_TRAILING
    enable_peak_breach: bool = LIVE_ENABLE_PEAK_BREACH
    trail_stop_pct: float = LIVE_TRAIL_STOP_PCT
    trail_min_profit_c: int = LIVE_TRAIL_MIN_PROFIT_C
    min_ask_c: int = LIVE_MIN_ASK_C
    max_ask_c: int = LIVE_MAX_ASK_C


@dataclass
class Position:
    ticker: str
    city: str
    fill_price_c: int
    count: int
    fill_time: str
    is_anchor: bool
    box_floor_f: float | None
    box_ceiling_f: float | None
    peak_ask_seen_c: int = 0  # for trailing stop
    margin_tier: str = "GOOD"  # for tier-based stops


@dataclass
class ReplayState:
    cash: float
    positions: dict[str, Position] = field(default_factory=dict)
    realized_pl: float = 0.0
    fees_paid: float = 0.0
    events: list[dict] = field(default_factory=list)
    traded_today: set[str] = field(default_factory=set)


def log_event(state: ReplayState, ts: str, kind: str, **details) -> None:
    state.events.append({"ts": ts, "kind": kind, **details})


def load_jsonl(p: Path) -> list[dict]:
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except Exception:
            pass
    return out


def fetch_settlements(event_ticker: str) -> dict[str, int | None]:
    """Get {ticker: settlement_value_centicents} per market for an event."""
    try:
        r = requests.get(f"https://api.elections.kalshi.com/v1/events/{event_ticker}",
                         timeout=10, headers={"Accept": "application/json"})
        if r.status_code != 200:
            return {}
        data = r.json()
        markets = (data.get("event") or data).get("markets") or []
        return {(m.get("ticker_name") or m.get("ticker") or ""):
                m.get("settlement_value_centicents") for m in markets}
    except Exception:
        return {}


def group_ticks(kalshi_hist: list[dict], forecast_hist: list[dict]) -> list[str]:
    """Return sorted list of unique tick timestamps."""
    tss = {r.get("ts") for r in kalshi_hist if r.get("ts")}
    tss.update(r.get("ts") for r in forecast_hist if r.get("ts"))
    return sorted(t for t in tss if t)


def kalshi_snapshot_at(kalshi_hist: list[dict], ts: str) -> dict[str, dict]:
    """Return {ticker: {yes_bid, yes_ask, last_price, ...}} at/before given ts."""
    out: dict[str, dict] = {}
    for r in kalshi_hist:
        if r.get("ts") and r["ts"] <= ts:
            t = r.get("ticker")
            if t:
                out[t] = r
    return out


def forecast_snapshot_at(forecast_hist: list[dict], ts: str) -> dict[str, dict]:
    """Return {city: {peak_so_far_f, temp_f, ...}} at/before given ts."""
    out: dict[str, dict] = {}
    for r in forecast_hist:
        if r.get("ts") and r["ts"] <= ts:
            city = r.get("city")
            if city:
                out[city] = r
    return out


def _leg_bounds(tkr: str) -> tuple[float, float] | None:
    """(floor, cap) for a '-Bx.5' leg, derived from its midpoint label.
    e.g. '...-B89.5' -> (89.0, 90.0)."""
    if "-B" not in tkr:
        return None
    try:
        mid = float(tkr.rsplit("-B", 1)[1])
    except Exception:
        return None
    return mid - 0.5, mid + 0.5


def select_leg(kalshi_snap: dict, floor_f: float, ceiling_f: float, series: str,
               actual_high: float | None, pdf_target: float | None,
               mp_floor: float | None = None, mp_cap: float | None = None) -> dict | None:
    """Mirror live_trader's leg-selection priority (live_trader.py:304-364):
      0. EXECUTE MAXWELL: the exact leg his "MOMENTUM SINGLE Primary" line names
         (mp_floor/mp_cap), if present and a live candidate
      1. leg containing actual_high (consensus median)   [fallback]
      2. leg containing Maxwell's pdf NWS/OM point estimate
      3. leg containing upper-60% of the box
      4. upper-middle leg by floor
    Restricted to legs fully inside Maxwell's box (floor>=bf, cap<=bc).

    Uses the same half-open [floor, cap) containment as live_trader (kept in
    lockstep). NOTE: historical decisions snapshots predate the momentum-leg
    extraction, so mp_floor/mp_cap will be None there and selection falls back to
    consensus-median (unchanged historical behavior); future snapshots carry it.
    """
    if floor_f is None or ceiling_f is None:
        return None
    candidates = []  # (floor, cap, ticker, market)
    for tkr, m in kalshi_snap.items():
        if not tkr.startswith(series + "-"):
            continue
        b = _leg_bounds(tkr)
        if not b:
            continue
        lo, hi = b
        if lo >= floor_f and hi <= ceiling_f:
            candidates.append((lo, hi, tkr, m))
    if not candidates:
        return None
    candidates.sort(key=lambda c: c[0])  # floor asc — deterministic, matches live's lower-wing rounding

    def _find_containing(probe: float | None) -> dict | None:
        if probe is None:
            return None
        # Half-open [floor, cap) — see live_trader._find_containing. A boundary
        # probe (e.g. 88.0) belongs to the bucket whose floor it is (88-89), not
        # the lower wing (87-88). Mirrors the live fix so the backtest stays faithful.
        for lo, hi, _tkr, m in candidates:
            if lo <= probe < hi:
                return m
        return None

    # 0. EXECUTE MAXWELL: his published primary leg, if it's a live candidate.
    if mp_floor is not None and mp_cap is not None:
        for lo, hi, _tkr, m in candidates:
            if lo == float(mp_floor) and hi == float(mp_cap):
                return m
    if (m := _find_containing(actual_high)):
        return m
    if (m := _find_containing(pdf_target)):
        return m
    if (m := _find_containing(floor_f + (ceiling_f - floor_f) * 0.6)):
        return m
    return candidates[len(candidates) // 2][3]  # upper-middle fallback


def try_entries(state: ReplayState, params: Params, ts: str,
                decisions: list[dict], kalshi_snap: dict, forecast_snap: dict,
                series_map: dict[str, str]) -> None:
    """Apply entry logic for picks not yet traded today."""
    for pick in decisions:
        city = pick.get("city")
        action = pick.get("action")
        pdf_status = (pick.get("pdf_status") or "").upper()
        if not city:
            continue
        # EXECUTE MAXWELL (mirror live_trader): his APPROVED is the decision; the
        # matrix HARD_BLOCK does NOT override it (sanity gates are the safety).
        # If pdf_status absent (historical snapshot), defer to matrix: require
        # ENTER and honor HARD_BLOCK.
        if pdf_status:
            if pdf_status != "APPROVED":
                continue
        else:
            if action == "HARD_BLOCK" or action != "ENTER":
                continue
        series = series_map.get(city)
        if not series:
            continue
        floor_f = pick.get("box_floor_f")
        ceiling_f = pick.get("box_ceiling_f")
        if floor_f is None or ceiling_f is None:
            continue
        # Find the market leg — mirror live's selection priority.
        actual_high = (forecast_snap.get(city) or {}).get("consensus_median_f")
        pdf_nws = pick.get("pdf_nws_f")
        pdf_om = pick.get("pdf_om_f")
        if pdf_nws is not None and pdf_om is not None:
            pdf_target = (float(pdf_nws) + float(pdf_om)) / 2
        elif pdf_nws is not None:
            pdf_target = float(pdf_nws)
        elif pdf_om is not None:
            pdf_target = float(pdf_om)
        else:
            pdf_target = None
        m = select_leg(kalshi_snap, floor_f, ceiling_f, series, actual_high, pdf_target,
                       mp_floor=pick.get("momentum_primary_leg_floor_f"),
                       mp_cap=pick.get("momentum_primary_leg_ceiling_f"))
        if not m:
            continue
        tkr = m.get("ticker")
        if not tkr or tkr in state.traded_today:
            continue
        ask = m.get("yes_ask_cents")
        if ask is None or ask < params.min_ask_c or ask > params.max_ask_c:
            continue

        # Price discipline (mirror live_trader): don't chase above Maxwell's
        # published entry price — if the market already moved past it the edge
        # has decayed. Only applies when his stated price was extracted.
        mp_price = pick.get("momentum_primary_price_c")
        if mp_price is not None and ask > mp_price + 5:
            continue

        # Sizing
        size_dollars = float(pick.get("size_dollars") or 0)
        size_dollars = min(size_dollars, params.per_position_max)
        if size_dollars <= 0 or state.cash < size_dollars:
            continue
        count = int(size_dollars * 100 / ask)
        if count <= 0:
            continue
        cost = count * ask / 100
        if cost > state.cash:
            continue
        fees = 0.01 * count  # rough fee estimate

        state.cash -= cost + fees
        state.fees_paid += fees
        pos = Position(
            ticker=tkr, city=city, fill_price_c=ask, count=count,
            fill_time=ts, is_anchor=False,  # anchor concept removed (EXECUTE-MAXWELL refactor)
            box_floor_f=floor_f, box_ceiling_f=ceiling_f,
            peak_ask_seen_c=ask,
            margin_tier=(pick.get("margin_tier") or "GOOD"),
        )
        state.positions[tkr] = pos
        state.traded_today.add(tkr)
        log_event(state, ts, "BUY", city=city, ticker=tkr,
                  price=ask, count=count, cost=round(cost, 4),
                  is_anchor=False, ev=((pick.get("pdf_v7_confidence") or 0) - ask))


def try_exits(state: ReplayState, params: Params, ts: str,
              decisions_by_city: dict[str, dict], kalshi_snap: dict,
              forecast_snap: dict) -> None:
    """Apply exit logic. Mutates state.positions, state.cash, state.realized_pl."""
    to_close: list[tuple[str, int, str]] = []  # (ticker, sell_price, reason)
    for tkr, pos in state.positions.items():
        m = kalshi_snap.get(tkr) or {}
        bid = m.get("yes_bid_cents")
        ask = m.get("yes_ask_cents")
        if ask is not None and ask > pos.peak_ask_seen_c:
            pos.peak_ask_seen_c = ask

        # Reason 1: matrix flipped (live: ENABLE_MATRIX_FLIP_EXIT, default False)
        matrix = decisions_by_city.get(pos.city)
        if params.enable_matrix_flip and matrix and matrix.get("action") in ("SKIP", "HARD_BLOCK"):
            sell_p = bid if (bid and bid > 0) else 1
            to_close.append((tkr, sell_p, f"matrix→{matrix['action']}"))
            continue

        # Reason 2: peak breach (ceiling overshoot) — live: ENABLE_PEAK_BREACH_EXIT
        obs = forecast_snap.get(pos.city) or {}
        peak = obs.get("peak_so_far_f")
        if params.enable_peak_breach and peak and pos.box_ceiling_f and peak >= pos.box_ceiling_f + 1:
            sell_p = bid if (bid and bid > 0) else 1
            to_close.append((tkr, sell_p, f"peak {peak} broke ceiling {pos.box_ceiling_f}"))
            continue

        # Reason 3: take-profit
        if ask is not None and ask >= params.take_profit_c:
            sell_p = bid if (bid and bid > 0) else ask
            to_close.append((tkr, sell_p, f"take-profit ask {ask}≥{params.take_profit_c}"))
            continue

        # Reason 4: trailing stop (uses bid) — live: ENABLE_TRAILING_STOP (default False).
        # Math mirrors live_trader: floor = max(peak-gap, peak*(1-pct)); only fires
        # once peak is at least trail_min_profit_c above fill.
        exit_price = bid if bid is not None else ask
        if (params.enable_trailing and exit_price is not None
                and pos.peak_ask_seen_c >= pos.fill_price_c + params.trail_min_profit_c):
            trail_floor = max(
                pos.peak_ask_seen_c - params.trail_gap_c,
                int(pos.peak_ask_seen_c * (1 - params.trail_stop_pct)),
            )
            if exit_price <= trail_floor:
                sell_p = bid if (bid and bid > 0) else 1
                to_close.append((tkr, sell_p,
                                 f"trailing stop bid {exit_price}≤{trail_floor}"))
                continue

        # Reason 5: hard stop (uses bid). Tier-based if enabled.
        if params.tiered_stops:
            tier_pcts = {"EXCELLENT": 0.40, "GOOD": 0.50, "ACCEPTABLE": 0.55, "FRAGILE": 0.65}
            stop_pct = tier_pcts.get(pos.margin_tier, params.hard_stop_pct)
        else:
            stop_pct = params.hard_stop_pct
        if exit_price is not None and exit_price <= pos.fill_price_c * stop_pct:
            sell_p = bid if (bid and bid > 0) else 1
            to_close.append((tkr, sell_p,
                             f"hard stop ({pos.margin_tier}) bid {exit_price}≤{int(pos.fill_price_c*stop_pct)}"))
            continue

    for tkr, sell_p, reason in to_close:
        pos = state.positions.pop(tkr)
        revenue = pos.count * sell_p / 100
        cost = pos.count * pos.fill_price_c / 100
        pnl = revenue - cost
        fees = 0.01 * pos.count
        state.cash += revenue - fees
        state.fees_paid += fees
        state.realized_pl += pnl - fees
        log_event(state, ts, "EXIT", city=pos.city, ticker=tkr,
                  price=sell_p, count=pos.count, pnl=round(pnl - fees, 4),
                  reason=reason)


def settle_remaining(state: ReplayState, settlements: dict[str, int],
                     d: _date) -> None:
    """At end of day, settle any still-open positions at v1/events settlement."""
    for tkr, pos in list(state.positions.items()):
        sv = settlements.get(tkr)
        if sv is None:
            continue
        # Settlement value in centicents (10000 = YES $1, 0 = NO $0)
        settle_value_dollars = sv / 10000
        revenue = pos.count * settle_value_dollars
        cost = pos.count * pos.fill_price_c / 100
        pnl = revenue - cost
        state.cash += revenue
        state.realized_pl += pnl
        log_event(state, f"{d.isoformat()}T18:00:00", "SETTLE",
                  city=pos.city, ticker=tkr,
                  settle_value_cc=sv, pnl=round(pnl, 4))
        state.positions.pop(tkr)


def build_decisions_provider(folder: Path, d: _date):
    """Return (provider, label) where provider(ts) -> the picks list ACTIVE at
    that tick, or None if no decisions exist.

    Faithful default: use the per-tick decisions/decisions-HHMM.json snapshots so
    entry eligibility and matrix-flip context evolve through the day exactly as
    they did live (an ENTER that flips to HARD_BLOCK stops new entries from then
    on). Explicit override: decisions-rescored.json (a single file) is used frozen
    for current-matrix counterfactual runs. Final fallback: decisions.json frozen.
    """
    def _picks(path: Path) -> list[dict]:
        try:
            return json.loads(path.read_text(encoding="utf-8")).get("positions") or []
        except Exception:
            return []

    rescored = folder / "decisions-rescored.json"
    if rescored.exists():
        picks = _picks(rescored)
        return (lambda ts: picks), "rescored (frozen, current-matrix counterfactual)"

    snaps: list[tuple[str, list[dict]]] = []
    sdir = folder / "decisions"
    if sdir.exists():
        for f in sorted(sdir.glob("decisions-*.json")):
            m = re.match(r"decisions-(\d{2})(\d{2})\.json$", f.name)
            if not m or f.name.startswith("decisions-0000"):  # skip overnight carryover
                continue
            snaps.append((f"{d.isoformat()}T{m.group(1)}:{m.group(2)}:00", _picks(f)))
    if snaps:
        snaps.sort(key=lambda x: x[0])

        def provider(ts: str) -> list[dict]:
            active = snaps[0][1]
            for st, picks in snaps:
                if st <= ts:
                    active = picks
                else:
                    break
            return active

        return provider, f"per-tick snapshots ({len(snaps)})"

    dj = folder / "decisions.json"
    if dj.exists():
        picks = _picks(dj)
        return (lambda ts: picks), "decisions.json (frozen)"
    return None, "none"


def replay_day(d: _date, params: Params) -> dict:
    folder = REPORTS / d.isoformat()
    if not folder.exists():
        return {"error": f"folder {folder} not found"}

    decisions_at, decisions_source = build_decisions_provider(folder, d)
    if decisions_at is None:
        return {"error": "no decisions snapshot found"}

    kalshi_hist = load_jsonl(folder / "kalshi-history.jsonl")
    forecast_hist = load_jsonl(folder / "forecast-history.jsonl")

    # Build city → series map
    try:
        from kalshi_live_prices import CITY_TO_SERIES
        series_map = CITY_TO_SERIES
    except Exception:
        series_map = {}

    # Walk ticks chronologically
    tick_ts_list = group_ticks(kalshi_hist, forecast_hist)
    if not tick_ts_list:
        return {"error": "no historical ticks for this day"}

    state = ReplayState(cash=params.starting_cash)

    for ts in tick_ts_list:
        kalshi_snap = kalshi_snapshot_at(kalshi_hist, ts)
        forecast_snap = forecast_snapshot_at(forecast_hist, ts)

        # Decisions active AT this tick (per-tick snapshots track live's flips).
        picks = decisions_at(ts)
        decisions_by_city = {p["city"]: p for p in picks if p.get("city")}

        # Kill switch check
        open_exposure = sum(
            (kalshi_snap.get(p.ticker) or {}).get("yes_ask_cents", p.fill_price_c) / 100 * p.count
            for p in state.positions.values()
        )
        worst_case = state.realized_pl - open_exposure
        if params.kill_enabled and worst_case <= -params.daily_max_loss:
            log_event(state, ts, "KILL_ACTIVE", worst_case=round(worst_case, 2))
            # Kill blocks NEW entries but still runs exits — see TODO P5 note.
            try_exits(state, params, ts, decisions_by_city, kalshi_snap, forecast_snap)
            continue

        try_exits(state, params, ts, decisions_by_city, kalshi_snap, forecast_snap)
        try_entries(state, params, ts, picks, kalshi_snap, forecast_snap, series_map)

    # Final settlement for anything still open
    # Get all events we have positions in
    events_to_settle = set()
    for tkr in list(state.positions.keys()):
        events_to_settle.add(tkr.rsplit("-", 1)[0])
    settlements: dict[str, int] = {}
    for evt in events_to_settle:
        settlements.update(fetch_settlements(evt))
    settle_remaining(state, settlements, d)

    return {
        "date": d.isoformat(),
        "params": params.__dict__,
        "decisions_source": decisions_source,
        "final_cash": round(state.cash, 4),
        "realized_pl": round(state.realized_pl, 4),
        "fees_paid": round(state.fees_paid, 4),
        "net_pl": round(state.realized_pl - state.fees_paid, 4),
        "num_trades": sum(1 for e in state.events if e.get("kind") == "BUY"),
        "num_exits": sum(1 for e in state.events if e.get("kind") == "EXIT"),
        "events": state.events,
    }


def render_md(result: dict) -> str:
    lines = [f"# Backtest replay — {result.get('date')}", ""]
    lines.append("## Parameters")
    for k, v in (result.get("params") or {}).items():
        lines.append(f"- {k}: `{v}`")
    lines.append("")
    lines.append("## Summary")
    lines.append(f"- Final cash: ${result.get('final_cash')}")
    lines.append(f"- Realized P&L: ${result.get('realized_pl')}")
    lines.append(f"- Fees paid: ${result.get('fees_paid')}")
    lines.append(f"- **Net P&L: ${result.get('net_pl')}**")
    lines.append(f"- Trades placed: {result.get('num_trades')}")
    lines.append(f"- Exits fired: {result.get('num_exits')}")
    lines.append("")
    lines.append("## Timeline")
    for e in result.get("events") or []:
        ts = e.get("ts", "")[11:16]
        kind = e.get("kind")
        if kind == "BUY":
            lines.append(f"- **{ts}** BUY {e['city']} @ {e['price']}¢ × {e['count']} "
                         f"(EV={e['ev']}¢, anchor={e['is_anchor']})")
        elif kind == "EXIT":
            lines.append(f"- **{ts}** EXIT {e['city']} @ {e['price']}¢ × {e['count']} "
                         f"P&L=${e['pnl']} — {e['reason']}")
        elif kind == "SETTLE":
            lines.append(f"- **settle** {e['city']} settle_cc={e['settle_value_cc']} P&L=${e['pnl']}")
        elif kind == "KILL_ACTIVE":
            lines.append(f"- **{ts}** ⛔ KILL ACTIVE (worst_case=${e['worst_case']})")
    return "\n".join(lines)


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("date", help="YYYY-MM-DD")
    p.add_argument("--hard-stop-pct", type=float, default=DEFAULT_HARD_STOP_PCT)
    p.add_argument("--tiered-stops", action="store_true")
    p.add_argument("--anchor-ev", type=int, default=DEFAULT_ANCHOR_EV)
    p.add_argument("--take-profit-c", type=int, default=DEFAULT_TAKE_PROFIT_C)
    p.add_argument("--trail-gap-c", type=int, default=DEFAULT_TRAIL_GAP_C)
    p.add_argument("--per-position-max", type=float, default=DEFAULT_PER_POSITION_MAX_DOLLARS)
    p.add_argument("--daily-max-loss", type=float, default=DEFAULT_DAILY_MAX_LOSS)
    p.add_argument("--no-pre-trigger", action="store_true")
    p.add_argument("--no-kill", action="store_true")
    p.add_argument("--starting-cash", type=float, default=7.35)
    p.add_argument("--out", default=None, help="output path (md). Default: same folder")
    args = p.parse_args()

    params = Params(
        hard_stop_pct=args.hard_stop_pct,
        tiered_stops=args.tiered_stops,
        anchor_ev=args.anchor_ev,
        take_profit_c=args.take_profit_c,
        trail_gap_c=args.trail_gap_c,
        per_position_max=args.per_position_max,
        daily_max_loss=args.daily_max_loss,
        pre_trigger=not args.no_pre_trigger,
        kill_enabled=not args.no_kill,
        starting_cash=args.starting_cash,
    )

    d = _date.fromisoformat(args.date)
    result = replay_day(d, params)
    if "error" in result:
        print(f"ERROR: {result['error']}")
        return 1

    md = render_md(result)
    out_md = Path(args.out) if args.out else REPORTS / d.isoformat() / "backtest.md"
    out_md.write_text(md, encoding="utf-8")
    out_json = out_md.with_suffix(".json")
    out_json.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(f"wrote {out_md}")
    print(f"wrote {out_json}")
    print()
    print(f"NET P&L: ${result['net_pl']}  (trades={result['num_trades']}, exits={result['num_exits']})")
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
