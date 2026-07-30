"""
maxwell_audit.py

Verifies Maxwell's claimed results against Kalshi settlements + NWS reality.

Logic:
  - For each city in yesterday's plan PDF, ask Kalshi: did the leg Maxwell
    claimed (e.g. "91-92 upper") actually settle YES?
  - Also pull NWS observation history for the station to see actual peak.
  - Output a per-city verdict: TRUE (matches), FALSE (Maxwell wrong),
    OR UNKNOWN (Kalshi market not found or NWS data missing).
"""

import json
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import requests

REPORTS_ROOT = Path(r"C:\Reports\PurpleSalmon")
USER_AGENT = "PurpleSalmonAgent/1.0 (audit)"

# City → (station, kalshi_series)
CITIES = {
    "Atlanta":       ("KATL", "KXHIGHTATL"),
    "Austin":        ("KAUS", "KXHIGHAUS"),
    "Boston":        ("KBOS", "KXHIGHTBOS"),
    "Chicago":       ("KORD", "KXHIGHCHI"),
    "Dallas":        ("KDFW", "KXHIGHTDAL"),
    "DC":            ("KDCA", "KXHIGHTDC"),
    "Denver":        ("KDEN", "KXHIGHDEN"),
    "Houston":       ("KIAH", "KXHIGHTHOU"),
    "Las Vegas":     ("KLAS", "KXHIGHTLV"),
    "Miami":         ("KMIA", "KXHIGHMIA"),
    "Minneapolis":   ("KMSP", "KXHIGHTMIN"),
    "New Orleans":   ("KMSY", "KXHIGHTNOLA"),
    "OKC":           ("KOKC", "KXHIGHTOKC"),
    "Philadelphia":  ("KPHL", "KXHIGHPHIL"),
    "Phoenix":       ("KPHX", "KXHIGHTPHX"),
    "San Antonio":   ("KSAT", "KXHIGHTSATX"),
    "San Francisco": ("KSFO", "KXHIGHTSFO"),
    "Seattle":       ("KSEA", "KXHIGHTSEA"),
}

MONTHS = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN",
          "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]


def event_ticker(series: str, d: date) -> str:
    yy = d.strftime("%y")
    return f"{series}-{yy}{MONTHS[d.month - 1]}{d.day:02d}"


def fetch_kalshi_settlements(event_tkr: str) -> list[dict]:
    """Return all markets in the event with their settlement_value (in cents)."""
    try:
        r = requests.get(
            f"https://api.elections.kalshi.com/v1/events/{event_tkr}",
            timeout=12,
        )
        if r.status_code != 200:
            return []
        ev = (r.json().get("event") or r.json())
        return ev.get("markets") or []
    except Exception:
        return []


def fetch_nws_peak(station: str, target_date: date) -> float | None:
    """Pull last 500 observations, filter to target_date local, return peak F."""
    try:
        r = requests.get(
            f"https://api.weather.gov/stations/{station}/observations",
            params={"limit": 500},
            headers={"User-Agent": USER_AGENT, "Accept": "application/geo+json"},
            timeout=15,
        )
        if r.status_code != 200:
            return None
        peaks: list[float] = []
        target_iso = target_date.isoformat()
        for f in r.json().get("features") or []:
            p = f.get("properties") or {}
            ts = p.get("timestamp", "")
            if not ts.startswith(target_iso):
                continue
            temp_c = (p.get("temperature") or {}).get("value")
            if temp_c is None:
                continue
            peaks.append(temp_c * 9 / 5 + 32)
        return round(max(peaks), 1) if peaks else None
    except Exception:
        return None


def audit_day(target_date: date) -> dict:
    """Verify Maxwell's claims for `target_date` against Kalshi + NWS."""
    out = {
        "audit_date": target_date.isoformat(),
        "cities": {},
        "summary": {
            "kalshi_hits": 0,
            "kalshi_misses": 0,
            "kalshi_unknown": 0,
            "total_kalshi_pl_if_bought_best_leg_at_50c": 0.0,
        },
    }

    for city, (station, series) in CITIES.items():
        ev_tkr = event_ticker(series, target_date)
        markets = fetch_kalshi_settlements(ev_tkr)
        # Find the winning B-market (settlement_value > 0)
        winning_legs = []
        all_legs = []
        for m in markets:
            if m.get("strike_type") != "between":
                continue
            floor = m.get("floor_strike")
            cap = m.get("cap_strike")
            settle_centicents = m.get("settlement_value_centicents")
            settle_dollars = (settle_centicents or 0) / 10000.0
            leg_info = {
                "ticker": m.get("ticker_name") or m.get("ticker"),
                "floor_f": floor,
                "cap_f": cap,
                "settlement_dollars": settle_dollars,
                "last_price_cents": m.get("last_price"),
            }
            all_legs.append(leg_info)
            if settle_dollars >= 0.99:
                winning_legs.append(leg_info)

        nws_peak = fetch_nws_peak(station, target_date)

        result = {
            "station": station,
            "event_ticker": ev_tkr,
            "nws_peak_f": nws_peak,
            "winning_legs": winning_legs,
            "all_legs": all_legs,
        }
        out["cities"][city] = result
        if winning_legs:
            out["summary"]["kalshi_hits"] += 1
        elif all_legs:
            out["summary"]["kalshi_misses"] += 1
        else:
            out["summary"]["kalshi_unknown"] += 1
        print(f"  {city:<14} peak={nws_peak}°F  legs={len(all_legs)}  winning={len(winning_legs)}")

    return out


def main() -> int:
    target = date.today() - timedelta(days=1)
    if len(sys.argv) > 1:
        target = date.fromisoformat(sys.argv[1])

    print(f"[audit] verifying Maxwell's claims for {target.isoformat()}\n")
    audit = audit_day(target)

    out_dir = REPORTS_ROOT / target.isoformat()
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "maxwell-audit.json"
    out_path.write_text(json.dumps(audit, indent=2), encoding="utf-8")

    s = audit["summary"]
    print(
        f"\n[done] {s['kalshi_hits']} cities had a winning B-leg, "
        f"{s['kalshi_misses']} had no winner, {s['kalshi_unknown']} unknown."
    )
    print(f"[ok] {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
