"""capture_2pm_quotes.py — live Kalshi quote capture for the 2pm-qualifier (READ-ONLY).

WHY: the qualifier's historical +4.0c was a lookahead phantom — the pipeline's
kalshi-history had a ~9am->~7pm gap for box legs, so the "2pm ask" was a morning
price paired with afternoon information. qualifier_2pm.py now requires a snapshot
<=20 min old at 19:00 UTC; THIS job provides it: runs shortly before 19:00 UTC,
reads today's watchlist (day-dir pavlov-agent.jsonl, first snapshot), resolves each
box leg to its Kalshi ticker (per-ticker quotes — the list endpoint returns null
prices), and APPENDS fresh rows to kalshi-history.jsonl in the pipeline's schema:
  {ts, ticker, yes_bid_cents, yes_ask_cents, last_price_cents, volume, recent_volume}
Never places orders. Safe to run multiple times (appends; qualifier takes last<=19:00).
"""
from __future__ import annotations
import json, re, sys
from datetime import date, datetime
from pathlib import Path

import requests

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

ROOT = Path(r"C:\Reports\PurpleSalmon")
API = "https://api.elections.kalshi.com/trade-api/v2"
S = requests.Session()
S.headers["Accept"] = "application/json"

# authoritative city->series mapping + event-code format (do NOT hand-roll: half the series
# have a T infix, e.g. KXHIGHTPHX / KXHIGHTBOS / KXHIGHTNOLA — a wrong map fails silently)
from pavlov_agent_settle import CITY_SERIES, event_code


def _cents(v):
    try:
        return round(float(v) * 100)
    except (TypeError, ValueError):
        return None


def event_markets(series: str, d: date) -> list[dict]:
    try:
        r = S.get(f"{API}/markets", params={"event_ticker": f"{series}-{event_code(d)}", "limit": 1000}, timeout=20)
        return r.json().get("markets", []) if r.status_code == 200 else []
    except Exception:
        return []


def match_leg(markets: list[dict], floor_f, ceiling_f):
    if floor_f is None and ceiling_f is None:
        return None
    mid = ((floor_f if floor_f is not None else ceiling_f - 2) +
           (ceiling_f if ceiling_f is not None else floor_f + 2)) / 2
    for m in markets:
        f, c = m.get("floor_strike"), m.get("cap_strike")
        if f is None and c is None:
            continue
        lo = f if f is not None else (c - 2)
        hi = c if c is not None else (f + 2)
        if abs((lo + hi) / 2 - mid) <= 1.0:
            return m.get("ticker")
    return None


def quote(ticker: str):
    try:
        r = S.get(f"{API}/markets/{ticker}", timeout=15)
        if r.status_code != 200:
            return None
        m = r.json().get("market", {})
        ask = _cents(m.get("yes_ask_dollars"));  ask = ask if ask is not None else m.get("yes_ask")
        bid = _cents(m.get("yes_bid_dollars"));  bid = bid if bid is not None else m.get("yes_bid")
        last = _cents(m.get("last_price_dollars")); last = last if last is not None else m.get("last_price")
        vol = m.get("volume_fp") or m.get("volume")
        try:
            vol = int(float(vol)) if vol is not None else None
        except (TypeError, ValueError):
            pass
        return dict(yes_bid_cents=bid, yes_ask_cents=ask, last_price_cents=last,
                    volume=vol, recent_volume=None)
    except Exception:
        return None


def main() -> int:
    d = date.today()
    daydir = ROOT / d.isoformat()
    pa = daydir / "pavlov-agent.jsonl"
    kh = daydir / "kalshi-history.jsonl"
    if not pa.exists():
        print(f"[2pm-capture] no watchlist yet ({pa}) — scraper hasn't produced today")
        return 0
    snaps = [json.loads(l) for l in pa.read_text(encoding="utf-8").splitlines() if l.strip()]
    if not snaps:
        print("[2pm-capture] empty watchlist file")
        return 0
    takes = snaps[0].get("takes", [])
    if not takes:
        print("[2pm-capture] watchlist has 0 takes — nothing to capture")
        return 0
    ev_cache: dict[str, list[dict]] = {}
    captured, failed = 0, 0
    ts = datetime.now().isoformat(timespec="seconds")
    with kh.open("a", encoding="utf-8") as f:
        for t in takes:
            series = CITY_SERIES.get(t.get("city"))
            for leg in t.get("legs", []):
                tkr = leg.get("ticker")
                if not tkr and series:
                    if series not in ev_cache:
                        ev_cache[series] = event_markets(series, d)
                    tkr = match_leg(ev_cache[series], leg.get("floor_f"), leg.get("ceiling_f"))
                if not tkr:
                    failed += 1
                    continue
                q = quote(tkr)
                if not q or q["yes_ask_cents"] is None:
                    failed += 1
                    continue
                f.write(json.dumps(dict(ts=ts, ticker=tkr, **q)) + "\n")
                captured += 1
                print(f"[2pm-capture] {t.get('city'):<14} {tkr} bid={q['yes_bid_cents']} ask={q['yes_ask_cents']}")
    print(f"[2pm-capture] {captured} leg quotes appended, {failed} failed -> {kh}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
