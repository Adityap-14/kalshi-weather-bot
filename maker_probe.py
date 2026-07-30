"""maker_probe.py — LIVE maker smoke test. ONE hard-capped order. Read before running.

Places a single 1-contract, post-only (maker, cannot cross/take) limit BUY at
bid+1c on a cheap, liquid 6/16 weather bucket. Max risk = the fill price (~15c).
Logs entry book + order response to maker-probe.jsonl for later fill/post-fill
analysis. NO loop, NO scaling, NO retry. Purpose: confirm the live maker plumbing
works + first feel. It does NOT statistically answer adverse selection (1 fill = noise).
"""
import datetime as dt, json, uuid, sys
import pavlov_agent_settle as pas, pavlov_agent_scraper as pscr
from structural_short_logger import top_of_book
from kalshi_auth import KalshiClient

MAX_PRICE_C = 40          # hard cap: never bid above 40c
COUNT = 1                 # hard cap: 1 contract

def main():
    c = KalshiClient()
    bal = (c.get_balance() or {}).get("balance", 0)
    print(f"balance: {bal}c")
    # target the live trading day(s) dynamically (today + tomorrow UTC), same as
    # maker_loop.py — never a hardcoded date (that goes stale and finds no markets).
    days = [dt.datetime.now(dt.timezone.utc).date()]
    days.append(days[0] + dt.timedelta(days=1))
    pick = None
    for city, series in (("Chicago", "KXHIGHCHI"), ("NYC", "KXHIGHNY"), ("DC", "KXHIGHTDC")):
        for day in days:
            try:
                mkts = pscr._live_event_markets(series, day)
            except Exception:
                continue
            for m in mkts or []:
                if m.get("strike_type") != "between" or m.get("floor_strike") is None or m.get("status") != "active":
                    continue
                bid, ask, depth = top_of_book(m["ticker"])
                if bid is None or ask is None or depth is None:
                    continue
                if 10 <= bid <= MAX_PRICE_C - 1 and (ask - bid) >= 2 and depth >= 20:
                    pick = (city, m["ticker"], bid, ask, depth); break
            if pick:
                break
        if pick:
            break
    if not pick:
        print("no suitable cheap liquid bucket right now — try during 18-24 UTC window"); return 1
    city, tk, bid, ask, depth = pick
    price = bid + 1
    if price >= ask or price > MAX_PRICE_C:
        print("safety abort: would cross or exceed cap"); return 1
    if price > bal:
        print(f"safety abort: price {price}c > balance {bal}c"); return 1
    print(f"\nORDER: {city} {tk}")
    print(f"  book bid{bid}/ask{ask} depth~{depth:.0f}")
    print(f"  -> BUY {COUNT} @ {price}c  post_only (maker)")
    body = {"ticker": tk, "client_order_id": str(uuid.uuid4()), "side": "yes",
            "type": "limit", "action": "buy", "yes_price": price, "count": COUNT,
            "post_only": True}
    resp = c.place_order(body)
    print("  response:", json.dumps(resp)[:400] if resp else "None (rejected/failed)")
    with open(r"C:\Reports\PurpleSalmon\maker-probe.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                            "city": city, "ticker": tk, "price": price, "entry_bid": bid,
                            "entry_ask": ask, "entry_depth": depth, "order": resp}) + "\n")
    print("  logged to maker-probe.jsonl")
    return 0

if __name__ == "__main__":
    sys.exit(main())
