"""Probe 3: direct slug lookups. Validate the slug format on a KNOWN past weather
event (Miami Apr 26 existed — we saw its market today), then check this week's
dates across cities. Decisive: 404s on all recent dates while the known-past one
resolves => Polymarket discontinued daily weather."""
import requests

S = requests.Session()
S.headers["Accept"] = "application/json"


def ev(slug):
    try:
        r = S.get("https://gamma-api.polymarket.com/events",
                  params={"slug": slug}, timeout=20)
        if r.status_code != 200:
            return f"http {r.status_code}"
        d = r.json()
        if not d:
            return "none"
        e = d[0]
        return f"EXISTS closed={e.get('closed')} mkts={len(e.get('markets', []))} title={str(e.get('title'))[:50]}"
    except requests.RequestException as x:
        return f"err {x}"


print("== validate slug format on known-past events ==")
for slug in ["highest-temperature-in-miami-on-april-26",
             "highest-temperature-in-miami-on-may-29",
             "highest-temperature-in-nyc-on-may-29",
             "highest-temperature-in-london-on-february-25"]:
    print(f"  {slug}: {ev(slug)}")

print("\n== this week ==")
for city in ["miami", "nyc", "denver", "chicago", "austin"]:
    for day in ["june-7", "june-8", "june-9", "june-10"]:
        slug = f"highest-temperature-in-{city}-on-{day}"
        res = ev(slug)
        if res != "none":
            print(f"  {slug}: {res}")
print("(only non-'none' results shown for this week; all-none = nothing listed)")
