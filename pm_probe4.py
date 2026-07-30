"""Probe 4: (a) dump the NYC June-10 event fully — bucket questions, per-market
closed/acceptingOrders/bid/ask — to decode the event-level closed=True puzzle and
see live quotes; (b) sweep city slugs for June 10 to map PM's current weather
coverage; (c) check how far ahead NYC lists."""
import requests

S = requests.Session()
S.headers["Accept"] = "application/json"


def event(slug):
    r = S.get("https://gamma-api.polymarket.com/events", params={"slug": slug}, timeout=20)
    d = r.json() if r.status_code == 200 else []
    return d[0] if d else None


print("== (a) NYC June 10 event detail ==")
e = event("highest-temperature-in-nyc-on-june-10")
if e:
    print(f"title={e.get('title')}  closed={e.get('closed')}  active={e.get('active')}  "
          f"negRisk={e.get('negRisk')}  endDate={str(e.get('endDate'))[:16]}")
    for m in e.get("markets", []):
        print(f"  Q: {str(m.get('question'))[:60]}")
        print(f"     closed={m.get('closed')} acceptingOrders={m.get('acceptingOrders')} "
              f"bid={m.get('bestBid')} ask={m.get('bestAsk')} vol={m.get('volume')} "
              f"end={str(m.get('endDate'))[:16]}")
else:
    print("  none")

print("\n== (b) which cities list for June 10 ==")
cities = ["nyc", "new-york-city", "miami", "los-angeles", "la", "chicago", "austin",
          "denver", "houston", "dallas", "atlanta", "boston", "seattle", "philadelphia",
          "san-francisco", "phoenix", "las-vegas", "minneapolis", "new-orleans",
          "san-antonio", "oklahoma-city", "washington-dc", "dc", "london", "seoul", "tokyo"]
found = []
for c in cities:
    ev = event(f"highest-temperature-in-{c}-on-june-10")
    if ev:
        found.append(c)
        print(f"  {c}: EXISTS ({len(ev.get('markets', []))} mkts)")
print(f"  -> listed for june-10: {found}")

print("\n== (c) how far ahead does NYC list ==")
for day in ["june-11", "june-12", "june-13"]:
    ev = event(f"highest-temperature-in-nyc-on-{day}")
    print(f"  {day}: {'EXISTS' if ev else 'none'}")
