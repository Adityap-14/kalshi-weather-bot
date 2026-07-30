import json
import requests

r = requests.get("https://api.elections.kalshi.com/v1/events/KXHIGHCHI-26MAY15", timeout=10)
d = r.json()
ev = d.get("event") or d
markets = ev.get("markets") or d.get("markets") or []
print(f"markets: {len(markets)}")
print("\nFULL FIRST MARKET:")
print(json.dumps(markets[0], indent=2, default=str)[:3000])
