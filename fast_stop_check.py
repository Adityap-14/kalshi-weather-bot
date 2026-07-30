"""Lightweight fast-stop checker. Runs every 1-2 min between pipeline ticks.

The main pipeline (12-15 min cadence) misses fast intraday price crashes.
Today (5/20) Minneapolis stop fired AFTER bid crashed to 0¢ — should have
fired at bid=26¢ much earlier. This script polls Kalshi between full pipeline
ticks and fires PRICE-BASED stops only (hard stop, take-profit).

What it does NOT do:
- Matrix-flip exits (needs decisions.json + fresh matrix run)
- Peak-breach exits (needs fresh forecast data)
- Trailing stops (needs full peak-ask history)
- New entries
- Decision agent

What it DOES:
- Read current Kalshi positions
- For each, get current bid from Kalshi
- If bid ≤ fill × HARD_PRICE_FLOOR_PCT → place sell at bid (or 1¢)
- If yes_ask ≥ TAKE_PROFIT_ASK_C → place sell at bid
- Cancel stale resting sells that are blocking exits
- Log to live-trades.jsonl with type FAST_STOP_*

Designed to be safe to run frequently. Idempotent: won't double-exit (checks
position_fp before placing).
"""
import json
import uuid
from datetime import date, datetime
from pathlib import Path

from kalshi_auth import KalshiClient

REPORTS_ROOT = Path(r"C:\Reports\PurpleSalmon")
ORDERS_LOG_NAME = "live-trades.jsonl"

# Same constants as live_trader to avoid drift
HARD_PRICE_FLOOR_PCT = 0.35
TAKE_PROFIT_ASK_C = 95
STALE_SELL_GAP_C = 10  # cancel resting sell if bid ≤ limit - 10


def today_dir() -> Path:
    return REPORTS_ROOT / date.today().isoformat()


def log_event(ev: dict) -> None:
    ev = {"ts": datetime.now().isoformat(timespec="seconds"), **ev}
    today_dir().mkdir(parents=True, exist_ok=True)
    with (today_dir() / ORDERS_LOG_NAME).open("a", encoding="utf-8") as f:
        f.write(json.dumps(ev) + "\n")


def our_filled_today_tickers() -> dict[str, dict]:
    """Read live-trades.jsonl to find tickers we entered today via the bot."""
    log_path = today_dir() / ORDERS_LOG_NAME
    if not log_path.exists():
        return {}
    ours: dict[str, dict] = {}
    for line in log_path.read_text(encoding="utf-8").splitlines():
        try:
            e = json.loads(line)
        except Exception:
            continue
        if e.get("type") in ("ORDER_PLACED", "ARB_PLACED") and e.get("ticker"):
            ours[e["ticker"]] = e
    return ours


def get_market_quote(client: KalshiClient, ticker: str) -> dict | None:
    """Fetch current bid/ask via v1/events for a specific ticker."""
    import requests
    # event = ticker without -Bxx.5 suffix
    event = ticker.rsplit("-", 1)[0]
    try:
        r = requests.get(f"https://api.elections.kalshi.com/v1/events/{event}",
                         timeout=8, headers={"Accept": "application/json"})
        if r.status_code != 200:
            return None
        data = r.json()
        markets = (data.get("event") or data).get("markets") or []
        for m in markets:
            if (m.get("ticker_name") or m.get("ticker")) == ticker:
                return {
                    "yes_bid_cents": m.get("yes_bid"),
                    "yes_ask_cents": m.get("yes_ask"),
                    "last_price_cents": m.get("last_price"),
                }
    except Exception:
        return None
    return None


def _try_acquire_exit_lock(ticker: str) -> bool:
    """Attempt to claim a per-ticker exit lock file. Returns True if acquired.
    Mirrors live_trader._try_acquire_exit_lock — prevents both processes from
    placing a sell in the same narrow window. Expires after 3 minutes."""
    lock_path = today_dir() / f"{ticker}.exit-lock"
    if lock_path.exists():
        age_s = datetime.now().timestamp() - lock_path.stat().st_mtime
        if age_s < 180:
            return False
    try:
        lock_path.write_text(datetime.now().isoformat(), encoding="utf-8")
    except Exception:
        pass
    return True


def cancel_stale_resting_sells(client: KalshiClient) -> int:
    """Cancel resting SELL orders where bid has crashed below limit-10¢."""
    orders = client.get_orders(status="resting")
    if not orders:
        return 0
    cancelled = 0
    for o in orders.get("orders") or []:
        if o.get("action") != "sell":
            continue
        ticker = o.get("ticker")
        oid = o.get("order_id")
        if not ticker or not oid:
            continue
        try:
            limit = int((o.get("yes_price")
                         or (float(o.get("yes_price_dollars") or 0) * 100)
                         or 0))
        except Exception:
            limit = 0
        if limit == 0:
            continue
        q = get_market_quote(client, ticker)
        if not q:
            continue
        bid = q.get("yes_bid_cents")
        if bid is None:
            continue
        if bid <= limit - STALE_SELL_GAP_C:
            try:
                client.cancel_order(oid)
                cancelled += 1
                log_event({"type": "FAST_CANCEL_STALE", "ticker": ticker,
                           "reason": f"resting SELL {limit}¢ vs bid {bid}¢"})
            except Exception as e:
                log_event({"type": "FAST_CANCEL_FAILED", "ticker": ticker,
                           "error": str(e)[:100]})
    return cancelled


def fire_price_stops(client: KalshiClient) -> int:
    """For each ticker we own, check price-based stop conditions."""
    pos_resp = client.get_positions()
    positions = (pos_resp or {}).get("market_positions") or []
    ours = our_filled_today_tickers()

    # Skip tickers already with a resting sell — don't duplicate
    resting = client.get_orders(status="resting") or {}
    open_sells: set[str] = set()
    for o in resting.get("orders") or []:
        if o.get("action") == "sell" and o.get("ticker"):
            open_sells.add(o["ticker"])

    fired = 0
    for p in positions:
        ticker = p.get("ticker", "")
        if not ticker.startswith("KXHIGH"):
            continue
        fp = float(p.get("position_fp") or 0)
        if fp <= 0:
            continue
        # Only act on positions we opened today (not stranded historical)
        opened_event = ours.get(ticker)
        if not opened_event:
            continue
        # Skip if we already have a resting sell on this ticker — exit already
        # in flight. Avoids duplicate-sell insufficient_balance errors.
        if ticker in open_sells:
            continue
        # Get fill price from opened_event
        fill_response = (opened_event.get("response") or {}).get("order") or {}
        try:
            fill_price_c = int(round(float(fill_response.get("yes_price_dollars") or 0) * 100))
            if fill_price_c <= 0:
                yp = fill_response.get("yes_price")
                if yp:
                    fill_price_c = int(yp)
        except Exception:
            fill_price_c = 0
        if fill_price_c <= 0:
            continue

        q = get_market_quote(client, ticker)
        if not q:
            continue
        bid = q.get("yes_bid_cents")
        ask = q.get("yes_ask_cents")

        should_exit = False
        reason = None
        # Hard stop (use bid — what we can actually sell at)
        if bid is not None and bid <= fill_price_c * HARD_PRICE_FLOOR_PCT:
            should_exit = True
            reason = (f"FAST hard stop: bid {bid}¢ ≤ "
                      f"{int(HARD_PRICE_FLOOR_PCT*100)}% of fill {fill_price_c}¢")
        # Take-profit
        elif ask is not None and ask >= TAKE_PROFIT_ASK_C:
            should_exit = True
            reason = f"FAST take-profit: ask {ask}¢ ≥ {TAKE_PROFIT_ASK_C}¢"

        if not should_exit:
            continue

        sell_price = bid if (bid is not None and bid > 0) else 1
        if sell_price > 99:
            sell_price = 99
        count = int(abs(fp))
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
        if not _try_acquire_exit_lock(ticker):
            log_event({"type": "FAST_LOCK_SKIP", "ticker": ticker,
                       "reason": "exit lock held — live_trader already placed sell"})
            continue

        log_event({"type": "FAST_EXIT_ATTEMPT", "ticker": ticker, "reason": reason,
                   "order": order_body})
        try:
            resp = client.place_order(order_body)
            if resp:
                log_event({"type": "FAST_EXIT_PLACED", "ticker": ticker,
                           "reason": reason,
                           "order_id": (resp.get("order") or {}).get("order_id"),
                           "response": resp})
                fired += 1
            else:
                log_event({"type": "FAST_EXIT_FAILED", "ticker": ticker, "reason": reason})
        except Exception as e:
            log_event({"type": "FAST_EXIT_FAILED", "ticker": ticker,
                       "error": str(e)[:120]})
    return fired


def main() -> int:
    # Gate 1: time-of-day. Weather markets settle by ~7 PM ET = 4 PM PT.
    # No point polling outside trading window. Saves Kalshi API calls.
    now = datetime.now()
    if now.hour < 5 or now.hour >= 18:
        # 5 AM - 6 PM local — covers all US weather market hours plus settlement
        print(f"[fast-stop] outside market hours ({now.hour}:00), exiting")
        return 0

    client = KalshiClient()

    # Gate 2: only run if we actually have open positions. No positions = nothing to stop.
    pos_resp = client.get_positions()
    open_positions = [
        p for p in (pos_resp or {}).get("market_positions") or []
        if float(p.get("position_fp") or 0) > 0 and (p.get("ticker") or "").startswith("KXHIGH")
    ]
    if not open_positions:
        print("[fast-stop] no open positions, exiting")
        return 0

    cancelled = cancel_stale_resting_sells(client)
    fired = fire_price_stops(client)
    print(f"[fast-stop] cancelled={cancelled} fired={fired} (open_positions={len(open_positions)})")
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
