"""Probe 2: when did Polymarket's weather markets LAST close? If the latest closed
temperature market is ~May 30 and nothing in June, PM discontinued daily weather
and the cross-venue play has no soft venue."""
import requests

S = requests.Session()
S.headers["Accept"] = "application/json"
hits, offset, scanned = [], 0, 0
while offset < 6000 and len(hits) < 40:
    r = S.get("https://gamma-api.polymarket.com/markets",
              params={"closed": "true", "limit": 100, "offset": offset,
                      "order": "endDate", "ascending": "false"}, timeout=30)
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
            hits.append((str(m.get("closedTime") or m.get("endDate"))[:10],
                         float(m.get("volume") or 0), q[:70]))
    offset += 100
print(f"scanned {scanned} most-recently-ended closed markets; temperature hits: {len(hits)}")
for e, v, q in hits[:15]:
    print(f"  closed {e}  vol ${v:,.0f}  {q}")
if hits:
    print(f"\nMOST RECENT temperature market close: {max(h[0] for h in hits)}")
