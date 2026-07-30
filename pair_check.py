"""Fresh quote check on the same-station cross-venue pairs (PM CLOB book + live
Kalshi quote). Run anytime; prints the live arb math with size."""
import datetime as dt
import json

import requests

import pavlov_agent_scraper as pscr

S = requests.Session()
S.headers["Accept"] = "application/json"

TARGETS = [("seattle", "KXHIGHTSEA", 66, 67),
           ("chicago", "KXHIGHCHI", 92, 93),
           ("atlanta", "KXHIGHTATL", 90, 91)]
DATE = dt.date(2026, 6, 10)


def clob_book(tid):
    try:
        r = S.get("https://clob.polymarket.com/book", params={"token_id": tid}, timeout=20)
        return r.json() if r.status_code == 200 else None
    except requests.RequestException:
        return None


def lvl(x):
    return f"{float(x['price']) * 100:.0f}c x {float(x['size']):.0f}"


for cs, series, lo, hi in TARGETS:
    slug = f"highest-temperature-in-{cs}-on-june-{DATE.day}-{DATE.year}"
    r = S.get("https://gamma-api.polymarket.com/events", params={"slug": slug}, timeout=20)
    ev = r.json()[0] if r.status_code == 200 and r.json() else None
    if not ev:
        print(f"{cs}: no event")
        continue
    mkt = next((m for m in ev["markets"]
                if f"between {lo}-{hi}" in (m.get("question") or "")), None)
    if not mkt:
        print(f"{cs}: no bucket")
        continue
    try:
        toks = json.loads(mkt.get("clobTokenIds") or "[]")
    except (json.JSONDecodeError, TypeError):
        toks = []
    b = clob_book(toks[0]) if toks else None
    asks = sorted(b.get("asks", []), key=lambda x: float(x["price"]))[:3] if b else []
    bids = sorted(b.get("bids", []), key=lambda x: -float(x["price"]))[:3] if b else []

    mkts = pscr._live_event_markets(series, DATE) or []
    kt = next((m for m in mkts if m.get("strike_type") == "between"
               and m.get("floor_strike") == lo), None)
    ka, kb, kv = pscr._market_quote(kt["ticker"]) if kt else (None, None, None)

    print(f"\n{cs.upper()} {lo}-{hi}  (same station)")
    print(f"  PM YES asks: {' | '.join(lvl(a) for a in asks) or 'empty'}")
    print(f"  PM YES bids: {' | '.join(lvl(x) for x in bids) or 'empty'}")
    print(f"  Kalshi {kt['ticker'] if kt else '?'}: ask {ka} bid {kb} vol {kv}")
    if asks and kb is not None:
        pa = float(asks[0]["price"]) * 100
        sz = float(asks[0]["size"])
        cost = pa + (100 - kb)
        print(f"  ARB(buy PM YES + K NO): {pa:.0f} + {100 - kb} = {cost:.0f}c "
              f"-> lock {100 - cost:+.0f}c gross, top-level size ~{sz:.0f}")
    if bids and ka is not None:
        pb = float(bids[0]["price"]) * 100
        cost = (100 - pb) + ka
        print(f"  ARB(buy PM NO + K YES): {100 - pb:.0f} + {ka} = {cost:.0f}c "
              f"-> lock {100 - cost:+.0f}c gross")
