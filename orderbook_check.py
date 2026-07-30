"""
orderbook_check.py — pre-entry liquidity analysis.

Fetches Kalshi orderbook depth for a ticker before entry and surfaces:
  - spread (best YES ask - best YES bid)
  - depth at our target ask price
  - depth within 5c of target (total available within 5c band)
  - estimated fill impact for our order size

In Kalshi's model:
  YES bids  = [[price_c, qty], ...]   people buying YES
  NO bids   = [[price_c, qty], ...]   people buying NO
  best YES ask = 100 - max(NO bid price)  [selling YES = buying NO]
  best YES bid = max(YES bid price)

Warnings are logged to orderbook-checks.jsonl and returned to the caller.
This is a WARN-only gate — thin books reduce fill quality but don't block entry.
"""

import json
import sys
from datetime import date, datetime
from pathlib import Path

REPORTS_ROOT = Path(r"C:\Reports\PurpleSalmon")
WARN_SPREAD_C = 20     # warn if spread > 20c
MIN_DEPTH = 2          # warn if fewer than 2 contracts within 5c of target ask


def analyze(orderbook: dict | None, target_ask_c: int, fill_count: int) -> dict:
    result: dict = {
        "spread_c": None,
        "depth_at_ask": 0,
        "depth_within_5c": 0,
        "best_yes_bid_c": None,
        "best_yes_ask_c": None,
        "warnings": [],
        "ok": True,
    }
    if not orderbook:
        result["warnings"].append("no orderbook returned")
        return result

    # orderbook_fp uses dollar-string price levels (yes_dollars/no_dollars);
    # legacy used integer-cent levels (yes/no). Normalize both to [price_c, qty].
    def _levels(key_fp, key_legacy):
        fp = orderbook.get(key_fp)
        if fp:
            out = []
            for lvl in fp:
                try:
                    out.append([round(float(lvl[0]) * 100), lvl[1]])
                except (TypeError, ValueError, IndexError):
                    pass
            return out
        return orderbook.get(key_legacy) or []

    yes_bids: list[list] = _levels("yes_dollars", "yes")
    no_bids: list[list] = _levels("no_dollars", "no")

    if yes_bids:
        result["best_yes_bid_c"] = max(row[0] for row in yes_bids)
    if no_bids:
        best_no_bid = max(row[0] for row in no_bids)
        result["best_yes_ask_c"] = 100 - best_no_bid

    if result["best_yes_bid_c"] is not None and result["best_yes_ask_c"] is not None:
        result["spread_c"] = result["best_yes_ask_c"] - result["best_yes_bid_c"]

    # Depth on the ask side: NO bids represent YES asks.
    # Someone who bids NO at price p is offering to sell YES at (100 - p).
    # We want to buy YES at target_ask_c, so we need NO bids at >= (100 - target_ask_c).
    yes_ask_floor = 100 - target_ask_c  # min NO bid price that fills our YES buy
    for row in no_bids:
        no_price_c, qty = row[0], row[1]
        yes_equivalent_ask = 100 - no_price_c
        if yes_equivalent_ask == target_ask_c:
            result["depth_at_ask"] += qty
        if abs(yes_equivalent_ask - target_ask_c) <= 5:
            result["depth_within_5c"] += qty

    if result["spread_c"] is not None and result["spread_c"] > WARN_SPREAD_C:
        result["warnings"].append(f"wide spread {result['spread_c']}c (>{WARN_SPREAD_C}c)")
        result["ok"] = False

    if result["depth_within_5c"] < MIN_DEPTH and fill_count > 1:
        result["warnings"].append(
            f"thin book: {result['depth_within_5c']} contracts within 5c of {target_ask_c}c, "
            f"need {fill_count}"
        )
        result["ok"] = False

    return result


def check(client, ticker: str, target_ask_c: int, fill_count: int, city: str) -> dict:
    """Fetch orderbook, analyze, log. Returns analysis dict."""
    td = REPORTS_ROOT / date.today().isoformat()
    td.mkdir(parents=True, exist_ok=True)

    raw = client.get_orderbook(ticker)
    # API now returns the book under "orderbook_fp" (dollar-string levels); fall
    # back to legacy "orderbook" (cents). Previously only read "orderbook" -> 100%
    # "no orderbook returned" blanks.
    ob = (raw or {}).get("orderbook_fp") or (raw or {}).get("orderbook")
    result = analyze(ob, target_ask_c, fill_count)
    result.update({
        "ts": datetime.now().isoformat(timespec="seconds"),
        "ticker": ticker,
        "city": city,
        "target_ask_c": target_ask_c,
        "fill_count": fill_count,
    })

    log_path = td / "orderbook-checks.jsonl"
    with log_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(result) + "\n")

    return result


def main() -> int:
    """Standalone: check orderbook for all tickers in today's kalshi-prices.json."""
    from kalshi_auth import KalshiClient
    td = REPORTS_ROOT / date.today().isoformat()
    prices_path = td / "kalshi-prices.json"
    if not prices_path.exists():
        print("[skip] no kalshi-prices.json today")
        return 0

    prices = json.loads(prices_path.read_text(encoding="utf-8"))
    client = KalshiClient()

    for ticker, m in (prices.get("by_ticker") or {}).items():
        ask = m.get("yes_ask_cents")
        if not ask:
            continue
        result = check(client, ticker, ask, 4, ticker)
        warn_str = ", ".join(result["warnings"]) if result["warnings"] else "ok"
        print(
            f"{ticker:<42} spread={result['spread_c']}c "
            f"depth5c={result['depth_within_5c']} [{warn_str}]"
        )

    return 0


if __name__ == "__main__":
    sys.exit(main())
