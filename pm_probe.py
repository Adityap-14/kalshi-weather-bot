"""One-off probe: do ANY open Polymarket markets mention temperature, and how are
their questions worded? Tells us whether cross_venue_scanner's 0-parse means
'nothing listed right now' or 'regex/paging missed them'."""
import requests

S = requests.Session()
S.headers["Accept"] = "application/json"
hits, offset, scanned = [], 0, 0
while offset < 8000:
    r = S.get("https://gamma-api.polymarket.com/markets",
              params={"closed": "false", "limit": 100, "offset": offset}, timeout=30)
    if r.status_code != 200:
        print("status", r.status_code, r.text[:120])
        break
    page = r.json()
    if not page:
        break
    for m in page:
        scanned += 1
        q = (m.get("question") or "")
        if "temperature" in q.lower():
            hits.append((q, m.get("bestBid"), m.get("bestAsk"),
                         str(m.get("endDate"))[:10], m.get("volume")))
    offset += 100
print(f"scanned {scanned} open markets; 'temperature' hits: {len(hits)}")
for q, b, a, e, v in hits[:20]:
    print(f"  [{e}] bid={b} ask={a} vol={v}  {q[:80]}")
if not hits:
    print("-> no open temperature markets on Polymarket right now (or they list later in the day)")
