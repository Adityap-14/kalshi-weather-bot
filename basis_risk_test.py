"""Basis-risk test for the cross-venue pair: on SAME-STATION city-dates, how often
did Polymarket's resolved winning bucket disagree with Kalshi's winning bucket?

PM resolves via Wunderground's station daily max; Kalshi via the NWS climate report
(ASOS). Usually identical for the same station — but any disagreement across a bucket
edge makes BOTH legs of the 'locked' pair lose. This joins resolved PM weather events
to Kalshi settlements and counts mismatches. $0, read-only.

Method: for each same-station city, walk recent dates; fetch the PM event by slug
(highest-temperature-in-{city}-on-{month}-{d}-2026); find its resolved winning bucket
(outcomePrices ~ 1); fetch Kalshi's winning bucket for the same date (cache first,
live API fallback); compare ranges.

Output: C:\\Reports\\PurpleSalmon\\basis-risk-report.md
"""
from __future__ import annotations

import datetime as dt
import glob
import json
import re
import time

import requests

import pavlov_agent_scraper as pscr

S = requests.Session()
S.headers["Accept"] = "application/json"

CACHE = r"C:\Reports\PurpleSalmon\kalshi_history"
OUT = r"C:\Reports\PurpleSalmon\basis-risk-report.md"

# same-station cities only (verified: PM desc station == our Kalshi settlement station)
# others (dallas=Love vs DFW, denver=Buckley vs DEN) are NOT pairs — excluded.
PAIR_CITIES = {
    "seattle": "KXHIGHTSEA", "chicago": "KXHIGHCHI", "atlanta": "KXHIGHTATL",
    # candidates to verify via description scan below (auto-checked):
    "nyc": "KXHIGHNY", "miami": "KXHIGHMIA", "austin": "KXHIGHAUS",
    "houston": "KXHIGHTHOU", "los-angeles": "KXHIGHLAX", "san-francisco": "KXHIGHTSFO",
}
# our Kalshi settlement stations (from metar cache) -> name fragments to expect in PM desc
STATION_NAMES = {
    "KXHIGHTSEA": ["seattle-tacoma"], "KXHIGHCHI": ["o'hare", "ohare"],
    "KXHIGHTATL": ["hartsfield"], "KXHIGHNY": ["laguardia", "la guardia"],
    "KXHIGHMIA": ["miami international"], "KXHIGHAUS": ["austin"],
    "KXHIGHTHOU": ["bush", "intercontinental"], "KXHIGHLAX": ["los angeles international", "lax"],
    "KXHIGHTSFO": ["san francisco international"],
}
MONTH_NAMES = ["january", "february", "march", "april", "may", "june", "july",
               "august", "september", "october", "november", "december"]
B_RE = re.compile(r"between (\d+)\s*-\s*(\d+)", re.I)
T_RE = re.compile(r"be (\d+)\W{0,4}F?\s*or\s*(higher|above|below|lower)", re.I)


def pm_event(slug):
    try:
        r = S.get("https://gamma-api.polymarket.com/events", params={"slug": slug}, timeout=20)
        d = r.json() if r.status_code == 200 else []
        return d[0] if d else None
    except requests.RequestException:
        return None


def pm_winner(e):
    """resolved event -> (kind, lo, hi, station_ok_desc) of the winning market."""
    for m in e.get("markets", []):
        try:
            prices = json.loads(m.get("outcomePrices") or "[]")
        except (json.JSONDecodeError, TypeError):
            continue
        if len(prices) == 2 and float(prices[0]) > 0.99:   # YES resolved
            q = m.get("question") or ""
            b = B_RE.search(q)
            if b:
                return ("between", int(b.group(1)), int(b.group(2)),
                        (m.get("description") or "").lower())
            t = T_RE.search(q)
            if t:
                v = int(t.group(1))
                kind = "ge" if t.group(2).lower() in ("higher", "above") else "le"
                return (kind, v, v, (m.get("description") or "").lower())
    return None


def kalshi_winner(series, d):
    """winning 'between' bucket (lo, hi) or tail for a date; cache first, live fallback."""
    code = f"{series}-{d.strftime('%y%b%d').upper()}"
    f = rf"{CACHE}\{series}\{code}.json"
    mkts = None
    for path in glob.glob(f):
        try:
            mkts = json.load(open(path, encoding="utf-8"))["markets"]
        except (json.JSONDecodeError, OSError, KeyError):
            pass
    if mkts is None:
        mkts = pscr._live_event_markets(series, d) or []
        time.sleep(0.2)
    for m in mkts:
        if m.get("result") == "yes":
            if m.get("strike_type") == "between" and m.get("floor_strike") is not None:
                return ("between", m["floor_strike"], m["cap_strike"])
            return (m.get("strike_type") or "?", m.get("floor_strike"), m.get("cap_strike"))
    return None


def main():
    rows = []
    today = dt.date.today()
    dates = [today - dt.timedelta(days=i) for i in range(2, 45)]   # settled range
    for cs, series in PAIR_CITIES.items():
        frags = STATION_NAMES.get(series, [])
        station_checked = False
        for d in dates:
            slug = f"highest-temperature-in-{cs}-on-{MONTH_NAMES[d.month - 1]}-{d.day}-{d.year}"
            e = pm_event(slug)
            time.sleep(0.12)
            if not e or not e.get("closed"):
                continue
            w = pm_winner(e)
            if not w:
                continue
            kind, lo, hi, desc = w
            station_ok = any(fr in desc for fr in frags) if frags else None
            if not station_checked and desc:
                station_checked = True
                print(f"[{cs}] station match: {station_ok}  "
                      f"(desc: ...{desc[desc.find('recorded at') : desc.find('recorded at') + 80]}...)",
                      flush=True)
            kw = kalshi_winner(series, d)
            if not kw:
                continue
            # Each winner constrains the station's daily max to an integer set.
            # Venue grids are often INTERLEAVED (PM 60-61 vs K 61-62 both contain 61),
            # so the right test is set-INTERSECTION, not label equality:
            #   overlap  -> consistent (a single true temp satisfies both)
            #   DISJOINT -> the two sources genuinely produced different temps
            def to_set(kind_, lo_, hi_):
                if kind_ == "between":
                    return set(range(int(lo_), int(hi_) + 1))
                if kind_ in ("ge", "greater", "greater_or_equal"):
                    base = lo_ if kind_ == "ge" else (lo_ + 0.5 if lo_ is not None else None)
                    return set(range(int(round(base)), 131)) if base is not None else None
                if kind_ in ("le", "less", "less_or_equal"):
                    base = hi_ if kind_ == "le" else (hi_ - 0.5 if hi_ is not None else None)
                    return set(range(-30, int(round(base)) + 1)) if base is not None else None
                return None
            pm_set = to_set(kind, lo, hi)
            k_set = to_set(kw[0], kw[1], kw[2])
            if pm_set is None or k_set is None:
                continue
            inter = pm_set & k_set
            exact = (kind == "between" and kw[0] == "between"
                     and lo == kw[1] and hi == kw[2])
            status = "EXACT" if exact else ("OVERLAP" if inter else "DISJOINT")
            rows.append({"city": cs, "date": d.isoformat(), "pm": f"{kind} {lo}-{hi}",
                         "kalshi": f"{kw[0]} {kw[1]}-{kw[2]}", "status": status,
                         "gap": (min(abs(a - b) for a in pm_set for b in k_set)
                                 if not inter else 0),
                         "station_ok": station_ok})
            if status == "DISJOINT":
                print(f"  {cs} {d}: PM {kind} {lo}-{hi} vs K {kw[0]} {kw[1]}-{kw[2]} "
                      f"-> *** DISJOINT ***", flush=True)
    n = len(rows)
    dis = [r for r in rows if r["status"] == "DISJOINT"]
    L = ["# Cross-Venue Basis-Risk Test v2 (PM/Wunderground vs Kalshi/NWS, same station)", "",
         f"Generated {dt.datetime.now().isoformat(timespec='seconds')}", "",
         "Venue bucket grids interleave, so consistency = the two winners' temperature "
         "ranges OVERLAP (one true temp satisfies both). DISJOINT = the sources genuinely "
         "disagreed on the station's daily max — the both-legs-lose scenario for a pair.", ""]
    if n:
        L.append(f"Joined settled city-dates: {n}  ·  DISJOINT: {len(dis)} "
                 f"({100 * len(dis) / n:.1f}%)")
        L += ["", "## Per-city", "",
              "| City | N | exact | overlap | DISJOINT | disjoint% | max gap °F |",
              "|------|---|-------|---------|----------|-----------|------------|"]
        for cs in sorted({r["city"] for r in rows}):
            rs = [r for r in rows if r["city"] == cs]
            d_ = [r for r in rs if r["status"] == "DISJOINT"]
            ex = sum(1 for r in rs if r["status"] == "EXACT")
            ov = sum(1 for r in rs if r["status"] == "OVERLAP")
            mg = max((r["gap"] for r in d_), default=0)
            L.append(f"| {cs} | {len(rs)} | {ex} | {ov} | {len(d_)} | "
                     f"{100 * len(d_) / len(rs):.0f}% | {mg} |")
        if dis:
            L += ["", "## Disjoint days (real source disagreement)",
                  "| City | Date | PM winner | Kalshi winner | gap °F |", "|---|---|---|---|---|"]
            L += [f"| {r['city']} | {r['date']} | {r['pm']} | {r['kalshi']} | {r['gap']} |"
                  for r in sorted(dis, key=lambda x: (x["city"], x["date"]))]
    L += ["", "## Read",
          "The pair trade pairs SAME-LABELED buckets, so the kill-criterion is the rate at "
          "which sources disagree enough to flip a bucket: disjoint% is the lower bound. "
          "Every disjoint day costs ~-85c vs the ~+10c lock => ~5% disjoint halves the "
          "edge, ~10% kills it. Cities with repeated disjoints (timezone-window or "
          "WU-vs-NWS drift) are OUT until the mechanism is understood. Also check "
          "station_ok=True per city."]
    open(OUT, "w", encoding="utf-8").write("\n".join(L) + "\n")
    print(f"\n[basis] wrote {OUT}  ({n} joined, {len(dis)} disjoint = "
          f"{100 * len(dis) / n if n else 0:.1f}%)")


if __name__ == "__main__":
    main()
