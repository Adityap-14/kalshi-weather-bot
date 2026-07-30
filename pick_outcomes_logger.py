"""Append one row per traded pick to pick-outcomes.jsonl at settlement.

Cross-references:
  decisions.json    — Maxwell call, matrix call, box, V7, tier
  live-trades.jsonl — ORDER_PLACED fills, EXIT_PLACED prices, anchor flags
  Kalshi v1/events  — settlement value (YES/NO), actual high

Schema (one row per (date, ticker)):
{
  "date": "2026-05-20",
  "city": "Houston",
  "ticker": "KXHIGHTHOU-26MAY20-B84.5",
  "maxwell_v7": 82,
  "margin_tier": "ACCEPTABLE",
  "matrix_action": "HARD_BLOCK",        // from decisions.json
  "matrix_score": 74,
  "matrix_threshold": 95,
  "anchor_triggered": true,             // from ORDER_PLACED ANCHOR_PLAY chain
  "strategy_tag": "anchor_override",    // matrix_enter | anchor_override | arb_routine | arb_recycle
  "box_floor_f": 84,
  "box_ceiling_f": 87,
  "fill_price_c": 19,
  "fill_count": 5,
  "exit_price_c": 11,
  "exit_reason": "matrix flipped to HARD_BLOCK",
  "settlement_value_cc": 0,             // 10000=YES, 0=NO, null=open
  "settled_box": "82-83",               // which box won YES (or null)
  "realized_pl": -0.40,
  "hold_to_settle_pl": -0.95,           // counterfactual if we'd held instead of stopping
  "logged_at": "2026-05-20T18:00:00"
}

Idempotent: if (date, ticker) already exists in ledger, skip.

Output: C:\\Reports\\PurpleSalmon\\pick-outcomes.jsonl  (cumulative across all days)
"""
import json
from datetime import date as _date
from pathlib import Path

import requests

REPORTS = Path(r"C:\Reports\PurpleSalmon")
LEDGER_PATH = REPORTS / "pick-outcomes.jsonl"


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


def already_logged(date_iso: str, ticker: str) -> bool:
    if not LEDGER_PATH.exists():
        return False
    for row in load_jsonl(LEDGER_PATH):
        if row.get("date") == date_iso and row.get("ticker") == ticker:
            return True
    return False


def settlement_for(event_ticker: str) -> dict[str, int | None]:
    """Return {ticker: settlement_value_centicents} for an event."""
    try:
        r = requests.get(f"https://api.elections.kalshi.com/v1/events/{event_ticker}",
                         timeout=10, headers={"Accept": "application/json"})
        if r.status_code != 200:
            return {}
        data = r.json()
        markets = (data.get("event") or data).get("markets") or []
        return {
            (m.get("ticker_name") or m.get("ticker") or ""):
                m.get("settlement_value_centicents")
            for m in markets
        }
    except Exception:
        return {}


def settled_box(event_ticker: str) -> str | None:
    """Which 'between' box settled YES? Return e.g. '82-83'."""
    try:
        r = requests.get(f"https://api.elections.kalshi.com/v1/events/{event_ticker}",
                         timeout=10).json()
        for m in (r.get("event") or r).get("markets") or []:
            if m.get("strike_type") != "between":
                continue
            sv = m.get("settlement_value_centicents")
            last = m.get("last_price")
            if sv == 10000 or (sv is None and last and last >= 95):
                f = m.get("floor_strike"); c = m.get("cap_strike")
                if f is not None and c is not None:
                    return f"{int(f)}-{int(c)}"
    except Exception:
        pass
    return None


def process_day(d: _date) -> int:
    folder = REPORTS / d.isoformat()
    if not folder.exists():
        return 0
    decisions_path = folder / "decisions.json"
    trades_path = folder / "live-trades.jsonl"
    if not decisions_path.exists() or not trades_path.exists():
        return 0
    try:
        decisions = json.loads(decisions_path.read_text(encoding="utf-8"))
    except Exception:
        return 0
    trades = load_jsonl(trades_path)

    # Build pick map by city
    pick_by_city = {p["city"]: p for p in decisions.get("positions") or [] if p.get("city")}

    # Walk trades to gather per-ticker fills + exits + anchor flags
    ticker_state: dict[str, dict] = {}
    for e in trades:
        tkr = e.get("ticker")
        if not tkr:
            continue
        s = ticker_state.setdefault(tkr, {
            "city": e.get("city"),
            "fill_price_c": None,
            "fill_count": 0,
            "exit_price_c": None,
            "exit_reason": None,
            "anchor_triggered": False,
            "strategy_tag": "matrix_enter",
        })
        t = e.get("type")
        if t == "ANCHOR_PLAY":
            s["anchor_triggered"] = True
            s["strategy_tag"] = "anchor_override"
        elif t == "ARB_PLACED":
            s["strategy_tag"] = "arb"
        elif t == "ORDER_PLACED":
            resp = (e.get("response") or {}).get("order") or {}
            try:
                s["fill_price_c"] = round(float(resp.get("yes_price_dollars") or 0) * 100)
                s["fill_count"] = float(resp.get("fill_count_fp") or 0)
            except Exception:
                pass
        elif t in ("EXIT_PLACED", "EXIT_ATTEMPT", "FAST_EXIT_PLACED", "FAST_EXIT_ATTEMPT"):
            # EXIT_ATTEMPT and FAST_EXIT_ATTEMPT carry full order dict.
            # EXIT_PLACED only has order_id (price already in attempt).
            o = e.get("order") or {}
            if o.get("yes_price") is not None:
                s["exit_price_c"] = o.get("yes_price")
            if e.get("reason"):
                s["exit_reason"] = e.get("reason")

    new_rows = 0
    for tkr, state in ticker_state.items():
        if state["fill_count"] == 0:
            continue  # didn't actually fill
        if already_logged(d.isoformat(), tkr):
            continue
        city = state["city"]
        pick = pick_by_city.get(city) or {}
        # Settlement
        evt = tkr.rsplit("-", 1)[0]
        evt_settle = settlement_for(evt)
        sv = evt_settle.get(tkr)
        settled = settled_box(evt)

        # P&L computation
        fill_p = state.get("fill_price_c") or 0
        cnt = state.get("fill_count") or 0
        exit_p = state.get("exit_price_c")
        if sv == 10000:
            # YES: contracts paid $1 each
            if exit_p is not None and cnt > 0:
                # Exit happened — recovered exit_p; remaining settled at $1.
                # We don't track partial fill counts post-exit precisely here.
                # Approximation: assume all sold at exit_p if exit_reason fired.
                realized = (exit_p / 100 - fill_p / 100) * cnt
            else:
                realized = (1.0 - fill_p / 100) * cnt
        elif sv == 0:
            # NO: contracts expire $0
            if exit_p is not None and cnt > 0:
                realized = (exit_p / 100 - fill_p / 100) * cnt
            else:
                realized = -(fill_p / 100) * cnt
        else:
            # Not yet settled — skip
            continue

        hold_to_settle_pl = (
            (1.0 - fill_p / 100) * cnt if sv == 10000
            else -(fill_p / 100) * cnt
        )

        # Box-pair counterfactual: what if we'd bought BOTH legs of Maxwell's box?
        # Pair = {lower_leg, upper_leg} where ticker_mid covers floor..ceiling
        # Approximation: assume we'd have spent ~2x the single-leg cost
        # (both legs at similar prices) and 1 of 2 settles YES = $1, other = $0.
        # Net per pair contract = (1 + 0) - (avg_fill × 2) = 1 - 2×fill
        # If box has 2 legs and one always wins per Maxwell's design, the better
        # pair P&L vs single is:
        #   pair_pl_per_contract = 1 - (2 × fill_p / 100)
        #   single_pl_per_contract = (1 if YES else 0) - fill_p / 100
        # So pair is better when single misses, worse when single hits.
        # This is a rough estimate — assumes pair leg prices == our fill price.
        pair_pl_estimate = None
        if pick.get("box_floor_f") is not None and pick.get("box_ceiling_f") is not None:
            box_width = float(pick["box_ceiling_f"]) - float(pick["box_floor_f"])
            if box_width >= 2:  # box spans 2+ legs
                # Per-contract: pair always wins one leg ($1), loses other ($0)
                # so each "pair unit" returns $1 for ~2 × fill cost
                # If single missed (NO): pair would have won = +1 vs single's -fill = save (fill)
                # If single hit (YES): pair would have paid $1 (vs single's $1) but cost 2x → costs fill more
                if sv == 0:
                    # Single missed; pair would have paid $1 on other leg
                    # Pair P&L per contract = 1 - 2×fill (net)
                    pair_pl_estimate = (1.0 - 2 * fill_p / 100) * cnt
                elif sv == 10000:
                    # Single hit; pair pays same $1 but cost 2x → P&L is single - fill cost
                    pair_pl_estimate = (1.0 - 2 * fill_p / 100) * cnt

        # Stop effectiveness categorization (new 5/20):
        # PROTECTIVE: stop saved money vs holding to settle (settlement was NO, exit recovered something)
        # LATE: stop fired but recovered ≤5¢ — bid was already near 0 (Minneapolis 5/20 scenario)
        # UNNECESSARY: stop fired but hold-to-settle would have paid YES → cost us money
        # NONE: no stop fired (held to settle)
        stop_effect = "NONE"
        if exit_p is not None:
            if sv == 10000:
                # Position settled YES — exiting was UNNECESSARY (left $1 - exit_p on table per contract)
                stop_effect = "UNNECESSARY"
            elif sv == 0:
                # Position settled NO — exit saved (fill - exit) per contract that would have been lost
                recovered_per_contract = exit_p
                if recovered_per_contract <= 5:
                    stop_effect = "LATE"  # recovered ≤5¢ — too late, no real save
                else:
                    stop_effect = "PROTECTIVE"  # recovered meaningful amount

        # Categorize stop type from reason
        stop_type = "none"
        reason_lower = (state.get("exit_reason") or "").lower()
        if "hard stop" in reason_lower:
            stop_type = "hard_stop"
        elif "take-profit" in reason_lower:
            stop_type = "take_profit"
        elif "trailing" in reason_lower:
            stop_type = "trailing_stop"
        elif "matrix" in reason_lower:
            stop_type = "matrix_flip"
        elif "peak" in reason_lower:
            stop_type = "peak_breach"
        elif "arb" in reason_lower:
            stop_type = "arb_thesis"

        row = {
            "date": d.isoformat(),
            "city": city,
            "ticker": tkr,
            "maxwell_v7": pick.get("pdf_v7_confidence"),
            "margin_tier": pick.get("margin_tier"),
            "matrix_action": pick.get("action"),
            "matrix_score": pick.get("score"),
            "matrix_threshold": pick.get("threshold"),
            "anchor_triggered": state["anchor_triggered"],
            "strategy_tag": state["strategy_tag"],
            "box_floor_f": pick.get("box_floor_f"),
            "box_ceiling_f": pick.get("box_ceiling_f"),
            "fill_price_c": fill_p,
            "fill_count": cnt,
            "exit_price_c": exit_p,
            "exit_reason": (state["exit_reason"] or "")[:120],
            "stop_type": stop_type,
            "stop_effect": stop_effect,
            "settlement_value_cc": sv,
            "settled_box": settled,
            "realized_pl": round(realized, 4),
            "hold_to_settle_pl": round(hold_to_settle_pl, 4),
            "stop_saved_dollars": round(realized - hold_to_settle_pl, 4),  # +ve = stop helped
            "pair_pl_estimate": round(pair_pl_estimate, 4) if pair_pl_estimate is not None else None,
            "pair_vs_single_delta": round(pair_pl_estimate - hold_to_settle_pl, 4) if pair_pl_estimate is not None else None,
            "logged_at": __import__("datetime").datetime.now().isoformat(timespec="seconds"),
        }
        with LEDGER_PATH.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")
        new_rows += 1
    return new_rows


def main() -> int:
    days = sorted(p.name for p in REPORTS.iterdir() if p.is_dir() and p.name.count("-") == 2)
    total = 0
    for dn in days:
        try:
            d = _date.fromisoformat(dn)
        except Exception:
            continue
        n = process_day(d)
        if n:
            print(f"{dn}: +{n} rows")
            total += n
    print(f"Total new rows: {total}")
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
