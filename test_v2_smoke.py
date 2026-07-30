"""One-shot V2 order smoke test (throwaway). Places exactly ONE real
post-only YES bid (1 contract, <=40c) on a liquid mid-band bucket to confirm
the V1->V2 migration: prints the translated V2 body, the RAW Kalshi response
(so we can verify where order_id lives), the normalized shape, and then
confirms the order actually rests via get_orders. Same safety envelope as
maker_loop (post_only, count 1, price <=40c)."""
import json, uuid, time, datetime as dt
import pavlov_agent_scraper as pscr, pavlov_agent_settle as pas
from structural_short_logger import top_of_book
from kalshi_auth import KalshiClient

c = KalshiClient()
print("balance:", (c.get_balance() or {}).get("balance"), "c")

day = dt.datetime.now(dt.timezone.utc).date()
cand = None
for city, series in pas.CITY_SERIES.items():
    for d in (day, day + dt.timedelta(days=1)):
        for m in (pscr._live_event_markets(series, d) or []):
            if (m.get("strike_type") != "between" or m.get("status") != "active"
                    or m.get("floor_strike") is None):
                continue
            bid, ask, depth = top_of_book(m["ticker"])
            if bid and ask and depth and 10 <= bid <= 39 and (ask - bid) >= 2 and depth >= 20:
                cand = (city, m["ticker"], bid, ask, depth)
                break
        if cand:
            break
    if cand:
        break

if not cand:
    print("no liquid candidate found right now — try again during the window")
    raise SystemExit(0)

city, tk, bid, ask, depth = cand
price = bid + 1
print(f"candidate: {city} {tk} bid{bid}/ask{ask} depth{depth} -> BUY 1 @ {price}c post_only")
body = {"ticker": tk, "client_order_id": str(uuid.uuid4()), "side": "yes",
        "type": "limit", "action": "buy", "yes_price": price, "count": 1, "post_only": True}
v2 = c._to_v2_order(body)
print("V2 body:", json.dumps(v2))
raw = c._request("POST", c._V2_ORDER_PATH, json_body=v2)
print("RAW RESP:", json.dumps(raw, indent=2)[:1000] if raw else raw)
print("normalized:", json.dumps(c._normalize_order_resp(raw)) if raw else None)

time.sleep(1.5)
ords = (c.get_orders(status="resting") or {}).get("orders") or []
print(f"resting orders now: {len(ords)}")
for o in ords[:8]:
    print("  ", o.get("ticker"), "oid=", o.get("order_id"), "status=", o.get("status"),
          "yes_price=", o.get("yes_price"), "price=", o.get("price"), "count=", o.get("remaining_count"))
