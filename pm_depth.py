"""Depth + resolution probe for the flagged cross-venue pairs. For each target
bucket (june-10): print the PM CLOB order book (price x size, top levels both
sides) and the market's resolution-source description. Answers: (1) is there real
SIZE at the quoted prices, (2) does PM settle on the same ASOS/NWS source as Kalshi?"""
import datetime as dt
import json

import requests

S = requests.Session()
S.headers["Accept"] = "application/json"

TARGETS = [  # (city-slug, lo, hi) for tomorrow's date
    ("seattle", 66, 67), ("seattle", 64, 65), ("dallas", 96, 97),
    ("chicago", 92, 93), ("atlanta", 90, 91), ("denver", 86, 87),
]
MONTH_NAMES = ["january", "february", "march", "april", "may", "june", "july",
               "august", "september", "october", "november", "december"]


def book(token_id):
    try:
        r = S.get("https://clob.polymarket.com/book", params={"token_id": token_id}, timeout=20)
        return r.json() if r.status_code == 200 else None
    except requests.RequestException:
        return None


# the flagged buckets are the 2026-06-10 events
date = dt.date(2026, 6, 10)
slug_day = f"{MONTH_NAMES[date.month - 1]}-{date.day}-{date.year}"
shown_desc = set()
for cs, lo, hi in TARGETS:
    slug = f"highest-temperature-in-{cs}-on-{slug_day}"
    r = S.get("https://gamma-api.polymarket.com/events", params={"slug": slug}, timeout=20)
    d = r.json() if r.status_code == 200 else []
    if not d:
        print(f"[{cs} {lo}-{hi}] event not found ({slug})")
        continue
    mkt = next((m for m in d[0].get("markets", [])
                if f"between {lo}-{hi}" in (m.get("question") or "")), None)
    if not mkt:
        print(f"[{cs} {lo}-{hi}] bucket not found")
        continue
    if cs not in shown_desc:
        shown_desc.add(cs)
        desc = (mkt.get("description") or "").replace("\n", " ")
        print(f"\n=== {cs} resolution description ===\n  {desc[:400]}")
    try:
        tokens = json.loads(mkt.get("clobTokenIds") or "[]")
    except (json.JSONDecodeError, TypeError):
        tokens = []
    if not tokens:
        print(f"[{cs} {lo}-{hi}] no clob token ids")
        continue
    b = book(tokens[0])   # YES token
    if not b:
        print(f"[{cs} {lo}-{hi}] no book")
        continue
    asks = sorted(b.get("asks", []), key=lambda x: float(x["price"]))[:4]
    bids = sorted(b.get("bids", []), key=lambda x: -float(x["price"]))[:4]
    print(f"\n[{cs} {lo}-{hi}] YES book:")
    print("  asks:", " | ".join(f"{float(a['price'])*100:.0f}c x {float(a['size']):.0f}" for a in asks) or "empty")
    print("  bids:", " | ".join(f"{float(a['price'])*100:.0f}c x {float(a['size']):.0f}" for a in bids) or "empty")
