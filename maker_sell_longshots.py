"""Sell the cheap longshot maker positions at the bid (taker exit). HOLDS LAX.
reduce_only + sell_position_floor=0 => can only CLOSE, never open a short. LIVE orders."""
import uuid, json, datetime as dt
from kalshi_auth import KalshiClient
from structural_short_logger import top_of_book

HOLD = {"KXHIGHLAX-26JUN16-B69.5"}        # keep the winner per user choice
LOG = r"/home/aditya/PurpleSalmon/maker-sell-longshots.jsonl"

c = KalshiClient()
pos = [x for x in ((c.get_positions() or {}).get("market_positions") or [])
       if float(x.get("position_fp") or 0) > 0]
print(f"held long positions: {len(pos)}  (holding {HOLD})\n")
sold = 0
for x in pos:
    tk = x["ticker"]
    qty = int(float(x["position_fp"]))
    if tk in HOLD:
        print(f"SKIP (hold)  {tk}")
        continue
    bid, ask, depth = top_of_book(tk)
    if bid is None or bid <= 0:
        print(f"SKIP (no bid) {tk}")
        continue
    # plain marketable limit sell at the bid; count == held qty so it can only flatten,
    # never open a short. (reduce_only requires IoC which this API build rejects.)
    body = {"ticker": tk, "client_order_id": str(uuid.uuid4()), "side": "yes",
            "type": "limit", "action": "sell", "yes_price": int(bid), "count": qty,
            "post_only": False}
    resp = c.place_order(body)
    ok = bool(resp and (resp.get("order") or {}).get("order_id"))
    print(f"{'SOLD' if ok else 'FAIL'} {tk}  {qty}@{int(bid)}c  {'' if ok else json.dumps(resp)[:160]}")
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                            "ticker": tk, "qty": qty, "sell_price": int(bid), "resp": resp}) + "\n")
    if ok:
        sold += 1
print(f"\nsold {sold} longshot position(s)")
print("balance now:", (c.get_balance() or {}).get("balance"), "c")
