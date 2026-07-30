import requests

# v2 series listing — works without auth for series discovery
r = requests.get(
    "https://api.elections.kalshi.com/trade-api/v2/series",
    params={"limit": 500},
    timeout=15,
)
print("status:", r.status_code)
if r.status_code != 200:
    print(r.text[:300])
    raise SystemExit

data = r.json()
series = data.get("series") or []
highs = [s for s in series if (s.get("ticker") or "").startswith("KXHIGH")]
print(f"Found {len(highs)} KXHIGH series of {len(series)} total:")
for s in highs:
    print(f"  {s.get('ticker'):<22}  {(s.get('title') or '')[:60]}")

# Also try the v2 events endpoint with weather category
r2 = requests.get(
    "https://api.elections.kalshi.com/trade-api/v2/events",
    params={"limit": 500, "with_nested_markets": False},
    timeout=15,
)
print("\n\nv2/events status:", r2.status_code)
events = (r2.json().get("events") or []) if r2.status_code == 200 else []
weather_events = [e for e in events if (e.get("event_ticker") or "").startswith("KXHIGH")]
print(f"Found {len(weather_events)} KXHIGH events:")
for e in weather_events[:40]:
    print(f"  {e.get('event_ticker'):<28}  {(e.get('title') or '')[:50]}")
