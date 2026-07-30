import requests
r = requests.get("https://api.elections.kalshi.com/v1/events/KXHIGHTMIN-26MAY18", timeout=10)
for m in (r.json().get("event") or r.json()).get("markets") or []:
    t = m.get("ticker_name") or ""
    if "B66" in t or "B68" in t or "B64" in t or "B70" in t:
        print(f'{t}: bid={m.get("yes_bid")} ask={m.get("yes_ask")} last={m.get("last_price")} vol={m.get("volume")}')
