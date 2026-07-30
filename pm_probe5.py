"""Probe 5: find the 2026 weather slug format + settle 'discontinued or not'.
(A) try year-suffixed event slugs; (B) date-window scan of markets ending late-May..
mid-June 2026 (both closed and open), grep temperature, print slugs verbatim."""
import requests

S = requests.Session()
S.headers["Accept"] = "application/json"


def events(slug):
    r = S.get("https://gamma-api.polymarket.com/events", params={"slug": slug}, timeout=20)
    d = r.json() if r.status_code == 200 else []
    if not d:
        return "none"
    e = d[0]
    return (f"EXISTS end={str(e.get('endDate'))[:10]} closed={e.get('closed')} "
            f"mkts={len(e.get('markets', []))}")


print("== (A) year-suffixed slug guesses ==")
for slug in ["highest-temperature-in-nyc-on-june-10-2026",
             "highest-temperature-in-nyc-on-june-9-2026",
             "highest-temperature-in-nyc-on-may-29-2026",
             "highest-temperature-in-miami-on-may-29-2026",
             "highest-temperature-in-miami-on-april-26-2026"]:
    print(f"  {slug}: {events(slug)}")


def window_scan(closed_flag, lo, hi, cap=4000):
    hits, offset, scanned = [], 0, 0
    while offset < cap:
        r = S.get("https://gamma-api.polymarket.com/markets",
                  params={"closed": closed_flag, "limit": 100, "offset": offset,
                          "end_date_min": lo, "end_date_max": hi}, timeout=30)
        if r.status_code != 200:
            print(f"  [http {r.status_code}] {r.text[:100]}")
            break
        page = r.json()
        if not page:
            break
        for m in page:
            scanned += 1
            q = (m.get("question") or "")
            if "temperature" in q.lower():
                hits.append((str(m.get("endDate"))[:10], m.get("slug"), q[:60]))
        offset += 100
    return scanned, hits


print("\n== (B1) CLOSED markets ending 2026-05-28 .. 2026-06-12 ==")
scanned, hits = window_scan("true", "2026-05-28T00:00:00Z", "2026-06-12T00:00:00Z")
print(f"  scanned {scanned}; temperature hits: {len(hits)}")
for e, s, q in hits[:12]:
    print(f"   end {e}  slug={s}")
    print(f"     {q}")

print("\n== (B2) OPEN markets ending 2026-06-09 .. 2026-06-20 ==")
scanned, hits = window_scan("false", "2026-06-09T00:00:00Z", "2026-06-20T00:00:00Z")
print(f"  scanned {scanned}; temperature hits: {len(hits)}")
for e, s, q in hits[:12]:
    print(f"   end {e}  slug={s}")
    print(f"     {q}")
