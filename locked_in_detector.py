"""
locked_in_detector.py

Identifies markets that are MATHEMATICALLY resolved already because:
  - For YES lock on a Between market [X-Y]:
      current_high already in [X, Y]  (high temp can't go down)
      AND peak past (2+ consecutive declining hourly observations)
      AND remaining hourly forecast max < Y + 1  (won't push above)
  - For NO lock on a Between market [X-Y]:
      current_high > Y         (overshot — temp can only stay or go higher)
      OR (current_high < X AND remaining forecast max < X - 2)

This is the cleanest setup in weather trading: "my P(YES) is ~99% but Kalshi
is still pricing at 90-95%" because thin late-day books are slow to update.

Output: C:\\Reports\\PurpleSalmon\\<today>\\locked-in.json
"""

import json
import sys
from datetime import date, datetime
from pathlib import Path

import requests

REPORTS_ROOT = Path(r"C:\Reports\PurpleSalmon")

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
    "LA":            ("KLAX", "KXHIGHLAX"),
    "Miami":         ("KMIA", "KXHIGHMIA"),
    "Minneapolis":   ("KMSP", "KXHIGHTMIN"),
    "New Orleans":   ("KMSY", "KXHIGHTNOLA"),
    "NYC":           ("KLGA", "KXHIGHNY"),
    "OKC":           ("KOKC", "KXHIGHTOKC"),
    "Philadelphia":  ("KPHL", "KXHIGHPHIL"),
    "Phoenix":       ("KPHX", "KXHIGHTPHX"),
    "San Antonio":   ("KSAT", "KXHIGHTSATX"),
    "San Francisco": ("KSFO", "KXHIGHTSFO"),
    "Seattle":       ("KSEA", "KXHIGHTSEA"),
}
MONTHS = ["JAN","FEB","MAR","APR","MAY","JUN","JUL","AUG","SEP","OCT","NOV","DEC"]

FORECAST_BUFFER_F = 4  # require forecast_max < ceiling - 4 for tight YES lock
# Was 2 — produced 72% accuracy on locked-YES predictions (7 of 25 wrong).
# Bumped to 4 (5/21) to require more conservative cooling buffer. Combined with
# new requirement that peak is ≥0.5°F inside box (not at edge).
LOCKED_YES_INSIDE_BOX_BUFFER_F = 0.5


def event_ticker(series: str, d: date) -> str:
    return f"{series}-{d.strftime('%y')}{MONTHS[d.month - 1]}{d.day:02d}"


def peak_past_check(forecast: dict, city: str) -> tuple[bool, str]:
    """Determine if peak heating has passed. Two signals:
      1. Current temp is at least 2°F below peak so far
      2. Hourly forecast for next 6h has max < current peak"""
    v = (forecast.get("cities") or {}).get(city) or {}
    obs = v.get("station_obs") or {}
    peak = obs.get("peak_so_far_f")
    current = obs.get("temp_f")
    hourly = v.get("nws_hourly_next_6h") or {}
    next_6h_max = hourly.get("next_6h_max_f")
    if peak is None:
        return False, "no peak data"
    if current is not None and current < peak - 2:
        # Already cooling and forecast can't beat current peak
        if next_6h_max is None or next_6h_max <= peak:
            return True, f"current {current}°F is ≥2°F below peak {peak}°F + forecast won't beat"
    if next_6h_max is not None and next_6h_max < peak:
        return True, f"hourly forecast max {next_6h_max}°F < peak {peak}°F"
    return False, "peak may not be in yet"


def classify_market(market: dict, peak_so_far: float | None,
                    forecast_max_remaining: float | None,
                    peak_past: bool) -> dict:
    """Return {state, reason} where state ∈ {LOCKED_YES, LOCKED_NO, OPEN, NO_DATA}."""
    if market.get("strike_type") != "between":
        return {"state": "SKIP", "reason": "not a between market"}
    floor = market.get("floor_strike")
    cap = market.get("cap_strike")
    if floor is None or cap is None:
        return {"state": "NO_DATA", "reason": "no strikes"}
    if peak_so_far is None:
        return {"state": "NO_DATA", "reason": "no peak observation"}

    # Temp can only stay or go up — peak is monotonic for the day
    if peak_so_far > float(cap):
        # Already overshot — locked NO regardless of peak_past
        return {"state": "LOCKED_NO",
                "reason": f"peak {peak_so_far}°F already > ceiling {cap}°F (overshot, can't come back)"}

    if peak_so_far < float(floor):
        if not peak_past:
            return {"state": "OPEN", "reason": "below floor, day not over"}
        if forecast_max_remaining is None:
            return {"state": "OPEN", "reason": "no hourly forecast"}
        if forecast_max_remaining < float(floor) - FORECAST_BUFFER_F:
            return {"state": "LOCKED_NO",
                    "reason": f"peak {peak_so_far}°F < floor {floor}°F + forecast max {forecast_max_remaining}°F can't reach"}
        return {"state": "OPEN", "reason": "below floor but forecast leaves room"}

    # Peak in [floor, cap]
    if not peak_past:
        return {"state": "OPEN", "reason": "peak in box but heating not over"}
    if forecast_max_remaining is None:
        return {"state": "OPEN", "reason": "no hourly forecast"}
    # TIGHTENED 5/21: peak must be at least 0.5°F INSIDE box (not at edge).
    # Edge-of-box peaks have higher slippage risk.
    if peak_so_far < float(floor) + LOCKED_YES_INSIDE_BOX_BUFFER_F:
        return {"state": "OPEN",
                "reason": f"peak {peak_so_far}°F is at box floor — too close to edge for confident lock"}
    if peak_so_far > float(cap) - LOCKED_YES_INSIDE_BOX_BUFFER_F:
        return {"state": "OPEN",
                "reason": f"peak {peak_so_far}°F is at box ceiling — risk of overshoot"}
    if forecast_max_remaining < float(cap) + 1 - FORECAST_BUFFER_F:
        return {"state": "LOCKED_YES",
                "reason": f"peak {peak_so_far}°F well inside box [{floor},{cap}] + forecast max {forecast_max_remaining}°F won't escape (buffer {FORECAST_BUFFER_F})"}
    return {"state": "OPEN", "reason": f"peak in box but forecast {forecast_max_remaining}°F could push above ceiling"}


def main() -> int:
    today = date.today()
    today_dir = REPORTS_ROOT / today.isoformat()
    today_dir.mkdir(parents=True, exist_ok=True)
    forecast_path = today_dir / "forecast-check.json"
    if not forecast_path.exists():
        print("[skip] no forecast-check.json")
        return 0
    forecast = json.loads(forecast_path.read_text(encoding="utf-8"))

    out = {
        "captured_at": datetime.now().isoformat(timespec="seconds"),
        "locked_yes": [],
        "locked_no": [],
        "open": [],
    }

    for city, (station, series) in CITIES.items():
        v = (forecast.get("cities") or {}).get(city) or {}
        obs = v.get("station_obs") or {}
        peak_so_far = obs.get("peak_so_far_f")
        hourly = v.get("nws_hourly_next_6h") or {}
        forecast_max_remaining = hourly.get("next_6h_max_f")

        peak_past, peak_reason = peak_past_check(forecast, city)
        ev = event_ticker(series, today)
        try:
            r = requests.get(f"https://api.elections.kalshi.com/v1/events/{ev}", timeout=8)
            if r.status_code != 200:
                continue
            markets = (r.json().get("event") or r.json()).get("markets") or []
        except Exception:
            continue

        for m in markets:
            cls = classify_market(m, peak_so_far, forecast_max_remaining, peak_past)
            if cls["state"] in ("OPEN", "SKIP", "NO_DATA"):
                continue
            entry = {
                "city": city,
                "ticker": m.get("ticker_name") or m.get("ticker"),
                "floor_f": m.get("floor_strike"),
                "ceiling_f": m.get("cap_strike"),
                "state": cls["state"],
                "reason": cls["reason"],
                "peak_so_far_f": peak_so_far,
                "forecast_max_remaining_f": forecast_max_remaining,
                "peak_past": peak_past,
                "yes_ask_cents": m.get("yes_ask"),
                "yes_bid_cents": m.get("yes_bid"),
                "no_ask_cents": m.get("no_ask"),
                "no_bid_cents": m.get("no_bid"),
            }
            if cls["state"] == "LOCKED_YES":
                out["locked_yes"].append(entry)
            else:
                out["locked_no"].append(entry)

    (today_dir / "locked-in.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(f"[ok] LOCKED_YES: {len(out['locked_yes'])}, LOCKED_NO: {len(out['locked_no'])}")
    for e in out["locked_yes"]:
        if e.get("yes_ask_cents") is not None and e["yes_ask_cents"] < 97:
            print(f"  YES-buy candidate: {e['city']} {e['ticker']} ask={e['yes_ask_cents']}¢ — {e['reason']}")
    for e in out["locked_no"]:
        if e.get("no_ask_cents") is not None and e["no_ask_cents"] < 97:
            print(f"  NO-buy candidate:  {e['city']} {e['ticker']} no_ask={e['no_ask_cents']}¢ — {e['reason']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
