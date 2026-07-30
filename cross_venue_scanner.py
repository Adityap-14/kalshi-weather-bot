"""Cross-venue weather scanner: Kalshi (sharp, deep) vs Polymarket (soft, thin).

THE IDEA (6/9 reframe): every test proved the Kalshi price is the best public
forecaster of city daily highs. Stop competing with it — USE it. Polymarket runs the
SAME daily city-high-temp markets, thin and retail. If PM drifts from Kalshi, buying
the PM side toward the Kalshi price = trading the world's best forecast against
retail. Outright bucket disagreement approaches arb:
    buy PM YES at pm_ask + Kalshi NO at (100 - kalshi_yes_bid) < 100c -> locked.

v2 (slug-direct): PM event slugs are deterministic WITH A YEAR SUFFIX —
`highest-temperature-in-nyc-on-june-10-2026` (verified live 6/9: open, 11 buckets).
Paging the open-markets list misses them (haystack too big), so we fetch events
directly for today/tomorrow x all 20 Kalshi cities.

READ-ONLY. Logs every matched pair to a JSONL ledger; persistence across runs is the
truth filter (one-run gaps are stale quotes — same lesson as market_scanner.py).

VERIFY BEFORE TRUSTING A FLAG:
  - PM resolution source must match Kalshi's ASOS station (read PM market description).
  - PM books are thin: bestBid/bestAsk may be dust. Check size before math.
  - Fees: Kalshi ~7% of winnings; PM ~0 but gas/withdrawal frictions.

Ledger:  C:\\Reports\\PurpleSalmon\\cross-venue-pairs.jsonl
Report:  C:\\Reports\\PurpleSalmon\\cross-venue-report.md
"""
from __future__ import annotations

import datetime as dt
import json
import re
import time
from pathlib import Path

import requests

import pavlov_agent_scraper as pscr   # _live_event_markets, _market_quote (Kalshi live)
import pavlov_agent_settle as pas     # CITY_SERIES

REPORTS = Path(r"C:\Reports\PurpleSalmon")
LEDGER = REPORTS / "cross-venue-pairs.jsonl"
OUT = REPORTS / "cross-venue-report.md"

GAMMA_EVENTS = "https://gamma-api.polymarket.com/events"
S = requests.Session()
S.headers["Accept"] = "application/json"

# Kalshi city -> candidate PM slug spellings (first hit wins)
CITY_SLUGS = {
    "NYC": ["nyc"], "Miami": ["miami"], "Denver": ["denver"], "Chicago": ["chicago"],
    "Austin": ["austin"], "LA": ["los-angeles", "la"], "Houston": ["houston"],
    "Dallas": ["dallas"], "Atlanta": ["atlanta"], "Boston": ["boston"],
    "Seattle": ["seattle"], "Philadelphia": ["philadelphia"],
    "San Francisco": ["san-francisco"], "Phoenix": ["phoenix"],
    "Las Vegas": ["las-vegas"], "Minneapolis": ["minneapolis"],
    "New Orleans": ["new-orleans"], "San Antonio": ["san-antonio"],
    "OKC": ["oklahoma-city", "okc"], "DC": ["washington-dc", "dc", "washington"],
}
MONTH_NAMES = ["january", "february", "march", "april", "may", "june", "july",
               "august", "september", "october", "november", "december"]

BETWEEN_RE = re.compile(r"between (\d+)\s*-\s*(\d+)", re.I)
TAIL_RE = re.compile(r"be (\d+)\W{0,4}F?\s*or\s*(higher|above|below|lower)", re.I)


def pm_event(slug):
    try:
        r = S.get(GAMMA_EVENTS, params={"slug": slug}, timeout=20)
        if r.status_code != 200:
            return None
        d = r.json()
        return d[0] if d else None
    except requests.RequestException:
        return None


def parse_bucket(question):
    """-> (kind, lo, hi) or None. kind: 'between'|'ge'|'le'."""
    m = BETWEEN_RE.search(question or "")
    if m:
        return "between", int(m.group(1)), int(m.group(2))
    m = TAIL_RE.search(question or "")
    if m:
        v = int(m.group(1))
        kind = "ge" if m.group(2).lower() in ("higher", "above") else "le"
        return kind, v, v
    return None


def pm_city_day(city, date):
    """Open PM bucket markets for one city/date, or []. Discovers working slug."""
    for cs in CITY_SLUGS.get(city, []):
        slug = f"highest-temperature-in-{cs}-on-{MONTH_NAMES[date.month - 1]}-{date.day}-{date.year}"
        e = pm_event(slug)
        if not e:
            continue
        out = []
        for m in e.get("markets", []):
            if m.get("closed") or m.get("acceptingOrders") is False:
                continue
            b = parse_bucket(m.get("question"))
            if not b:
                continue
            try:
                bid = float(m["bestBid"]) * 100 if m.get("bestBid") is not None else None
                ask = float(m["bestAsk"]) * 100 if m.get("bestAsk") is not None else None
            except (TypeError, ValueError):
                bid = ask = None
            out.append({"kind": b[0], "lo": b[1], "hi": b[2],
                        "question": (m.get("question") or "")[:80],
                        "cond": m.get("conditionId"), "slug": slug,
                        "pm_bid": round(bid, 1) if bid is not None else None,
                        "pm_ask": round(ask, 1) if ask is not None else None,
                        "pm_vol": float(m.get("volume") or 0)})
        if out:
            return out
    return []


def kalshi_bucket(series, d, kind, lo, hi):
    """Kalshi market matching a PM bucket -> live quote dict or None."""
    mkts = pscr._live_event_markets(series, d) or []
    tgt = None
    for m in mkts:
        st = m.get("strike_type")
        if kind == "between" and st == "between":
            if m.get("floor_strike") == lo and m.get("cap_strike") == hi:
                tgt = m; break
        elif kind == "ge" and st in ("greater", "greater_or_equal"):
            fs = m.get("floor_strike")
            if fs is not None and abs(fs - (lo - 0.5)) <= 1:
                tgt = m; break
        elif kind == "le" and st in ("less", "less_or_equal"):
            cs_ = m.get("cap_strike")
            if cs_ is not None and abs(cs_ - (hi + 0.5)) <= 1:
                tgt = m; break
    if not tgt:
        return None
    ask, bid, vol = pscr._market_quote(tgt["ticker"])
    return {"ticker": tgt["ticker"], "k_ask": ask, "k_bid": bid, "k_vol": vol}


def scan(days_ahead=2):
    today = dt.date.today()
    dates = [today + dt.timedelta(days=i) for i in range(days_ahead)]
    pairs, coverage = [], {}
    now = dt.datetime.now().isoformat(timespec="seconds")
    for date in dates:
        for city, series in pas.CITY_SERIES.items():
            pm = pm_city_day(city, date)
            time.sleep(0.15)
            if not pm:
                continue
            coverage.setdefault(date.isoformat(), []).append(city)
            for p in pm:
                k = kalshi_bucket(series, date, p["kind"], p["lo"], p["hi"])
                time.sleep(0.15)
                if not k or k["k_ask"] is None:
                    continue
                rec = {"ts": now, "city": city, "date": date.isoformat(), **p, **k}
                if rec["pm_ask"] is not None and rec["k_bid"] is not None:
                    rec["arb_yes"] = round(rec["pm_ask"] + (100 - rec["k_bid"]), 1)
                if rec["pm_bid"] is not None and rec["k_ask"] is not None:
                    rec["arb_no"] = round((100 - rec["pm_bid"]) + rec["k_ask"], 1)
                pm_mid = ((rec["pm_bid"] + rec["pm_ask"]) / 2
                          if rec["pm_bid"] is not None and rec["pm_ask"] is not None else None)
                k_mid = ((rec["k_ask"] + rec["k_bid"]) / 2
                         if rec["k_ask"] is not None and rec["k_bid"] is not None else None)
                if pm_mid is not None and k_mid is not None:
                    rec["mid_gap"] = round(k_mid - pm_mid, 1)   # >0: PM cheap vs Kalshi
                pairs.append(rec)
                print(f"  [{city} {date} {p['kind']} {p['lo']}-{p['hi']}] "
                      f"PM {rec['pm_bid']}/{rec['pm_ask']} vs K {rec['k_bid']}/{rec['k_ask']} "
                      f"gap={rec.get('mid_gap')} arbY={rec.get('arb_yes')} arbN={rec.get('arb_no')}",
                      flush=True)
    print(f"[scan] PM coverage: {coverage}", flush=True)
    if pairs:
        with LEDGER.open("a", encoding="utf-8") as fh:
            for r in pairs:
                fh.write(json.dumps(r) + "\n")
    report(pairs, coverage)
    return pairs


def _persistence():
    """(cond) -> distinct scan timestamps where |mid_gap| >= 5c."""
    seen = {}
    if LEDGER.exists():
        for ln in LEDGER.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(ln)
            except json.JSONDecodeError:
                continue
            if abs(r.get("mid_gap") or 0) >= 5:
                seen.setdefault(r.get("cond"), set()).add(r.get("ts"))
    return {k: len(v) for k, v in seen.items()}


def report(pairs, coverage):
    pers = _persistence()
    lines = ["# Cross-Venue Weather Scanner — Kalshi vs Polymarket", "",
             f"Generated {dt.datetime.now().isoformat(timespec='seconds')}  ·  "
             f"matched pairs this scan: {len(pairs)}", "",
             f"PM coverage this scan: {json.dumps(coverage)}", "",
             "**Sharp->soft thesis ($0, read-only).** mid_gap = kalshi_mid − pm_mid "
             "(>0: PM cheap vs the best forecast). arb_yes = pm_ask + (100−k_bid); "
             "arb_no = (100−pm_bid) + k_ask; either < 100 = locked pair before "
             "fees/fills. TRUST ONLY gaps persisting across scans with real PM size; "
             "verify PM resolution source == Kalshi ASOS station before any real pair.", ""]
    if pairs:
        lines += ["| City | Date | Bucket | PM bid/ask | K bid/ask | gap¢ | arbY¢ | arbN¢ | PM vol$ | persist |",
                  "|------|------|--------|-----------|-----------|------|-------|-------|---------|---------|"]
        for r in sorted(pairs, key=lambda x: -(abs(x.get("mid_gap") or 0))):
            lines.append(
                f"| {r['city']} | {r['date']} | {r['kind']} {r['lo']}-{r['hi']} | "
                f"{r['pm_bid']}/{r['pm_ask']} | {r['k_bid']}/{r['k_ask']} | "
                f"{r.get('mid_gap', '—')} | {r.get('arb_yes', '—')} | {r.get('arb_no', '—')} | "
                f"{r['pm_vol']:,.0f} | x{pers.get(r.get('cond'), 0)} |")
    else:
        lines.append("_No matched pairs (PM lists only some cities, or Kalshi quotes "
                     "unavailable at this hour). Re-run during US daytime._")
    lines += ["", "_Re-run to grow persistence. |gap| >= 10c at x3+ with real PM volume = "
              "first live fillable edge candidate; x1 = noise until proven otherwise._"]
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"[scan] wrote {OUT}", flush=True)


if __name__ == "__main__":
    scan()
