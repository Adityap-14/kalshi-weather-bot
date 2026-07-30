"""Cancel resting Kalshi orders that are stale (limit < current ask − 10c)."""
import requests
from kalshi_auth import KalshiClient

c = KalshiClient()
orders = c.get_orders(status="resting")
for o in (orders or {}).get("orders") or []:
    ticker = o.get("ticker") or ""
    # yes_price field name varies — try a few
    limit = o.get("yes_price") or o.get("price") or 0
    oid = o.get("order_id")
    # Use v1 events for reliable bid/ask
    series_event = ticker.rsplit("-", 1)[0]  # e.g. "KXHIGHTMIN-26MAY18"
    r = requests.get(f"https://api.elections.kalshi.com/v1/events/{series_event}", timeout=10)
    current_ask = None
    if r.status_code == 200:
        for m in (r.json().get("event") or r.json()).get("markets") or []:
            if (m.get("ticker_name") or "") == ticker:
                current_ask = m.get("yes_ask")
                break
    print(f"{ticker}: my limit={limit}c, current ask={current_ask}c")
    if current_ask is not None and limit and current_ask > limit + 10:
        print("  -> stale, CANCELLING")
        resp = c.cancel_order(oid)
        print(f"  resp: {resp}")
    elif limit == 0 or limit is None:
        # Limit price missing from API — assume stale, cancel
        print("  -> no limit info, CANCELLING to be safe")
        resp = c.cancel_order(oid)
        print(f"  resp: {resp}")
    else:
        print("  -> keep")
