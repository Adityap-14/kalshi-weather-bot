"""
forecast_check.py

Fetches today's NWS forecast high, Open-Meteo forecast high, and current
station observation for each of the 20 Pavlov cities. Writes a JSON file
to C:\\Reports\\PurpleSalmon\\<today>\\forecast-check.json that the decision
agent uses as independent verification of the PDF's claimed values.

Both APIs are free and require no auth. NWS just wants a User-Agent string.
"""

import json
import statistics
import sys
from datetime import date, datetime
from pathlib import Path

import requests

REPORTS_ROOT = Path(r"C:\Reports\PurpleSalmon")
USER_AGENT = "PurpleSalmonAgent/1.0 (adi340027@gmail.com)"
REQ_TIMEOUT = 12

# (station code, lat, lon)
CITIES: dict[str, tuple[str, float, float]] = {
    "Atlanta":       ("KATL", 33.64, -84.43),
    "Austin":        ("KAUS", 30.27, -97.74),
    "Boston":        ("KBOS", 42.36, -71.06),
    "Chicago":       ("KORD", 41.97, -87.91),
    "Dallas":        ("KDFW", 32.90, -97.04),
    "DC":            ("KDCA", 38.85, -77.04),
    "Denver":        ("KDEN", 39.86, -104.67),
    "Houston":       ("KIAH", 29.98, -95.34),
    "Las Vegas":     ("KLAS", 36.08, -115.15),
    "LA":            ("KLAX", 33.94, -118.41),
    "Miami":         ("KMIA", 25.79, -80.29),
    "Minneapolis":   ("KMSP", 44.88, -93.22),
    "New Orleans":   ("KMSY", 29.99, -90.26),
    "NYC":           ("KLGA", 40.78, -73.87),
    "OKC":           ("KOKC", 35.39, -97.60),
    "Philadelphia":  ("KPHL", 39.87, -75.24),
    "Phoenix":       ("KPHX", 33.43, -112.01),
    "San Antonio":   ("KSAT", 29.53, -98.47),
    "San Francisco": ("KSFO", 37.62, -122.37),
    "Seattle":       ("KSEA", 47.45, -122.31),
}


def get_nws_high(lat: float, lon: float) -> tuple[int | None, str, dict]:
    """Return today's NWS daytime high, the forecaster's text, and a next-6h hourly
    forecast max derived from the gridpoint hourly endpoint."""
    try:
        r = requests.get(
            f"https://api.weather.gov/points/{lat},{lon}",
            headers={"User-Agent": USER_AGENT, "Accept": "application/geo+json"},
            timeout=REQ_TIMEOUT,
        )
        r.raise_for_status()
        props = r.json()["properties"]
        forecast_url = props["forecast"]
        hourly_url = props.get("forecastHourly")

        r2 = requests.get(
            forecast_url,
            headers={"User-Agent": USER_AGENT, "Accept": "application/geo+json"},
            timeout=REQ_TIMEOUT,
        )
        r2.raise_for_status()
        periods = r2.json()["properties"]["periods"]
        today_iso = date.today().isoformat()
        high = None
        text = ""
        # Only use a daytime period whose startTime falls on TODAY. Late in the
        # afternoon NWS's first daytime period rolls to tomorrow — that's
        # not the day we're betting on.
        for p in periods:
            if not p.get("isDaytime"):
                continue
            start = (p.get("startTime") or "")[:10]
            if start == today_iso:
                high = int(p["temperature"])
                text = p.get("shortForecast", "") + " | " + p.get("detailedForecast", "")[:200]
                break
        if high is None:
            text = "today's daytime period is past — use peak_so_far instead"

        hourly_info: dict = {}
        if hourly_url:
            try:
                r3 = requests.get(
                    hourly_url,
                    headers={"User-Agent": USER_AGENT, "Accept": "application/geo+json"},
                    timeout=REQ_TIMEOUT,
                )
                r3.raise_for_status()
                hperiods = (r3.json()["properties"]["periods"] or [])[:6]
                if hperiods:
                    temps = [p["temperature"] for p in hperiods if p.get("temperature") is not None]
                    hourly_info = {
                        "next_6h_max_f": max(temps) if temps else None,
                        "next_6h_min_f": min(temps) if temps else None,
                        "temps_next_6h": temps,
                    }
            except Exception:
                pass

        return (high, text or "no daytime period", hourly_info)
    except Exception as e:
        return None, f"error: {e}", {}


def get_openmeteo_high(lat: float, lon: float) -> int | None:
    try:
        r = requests.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": lat,
                "longitude": lon,
                "daily": "temperature_2m_max",
                "temperature_unit": "fahrenheit",
                "timezone": "auto",
                "forecast_days": 1,
            },
            timeout=REQ_TIMEOUT,
        )
        r.raise_for_status()
        maxes = r.json().get("daily", {}).get("temperature_2m_max") or []
        if maxes:
            return round(maxes[0])
        return None
    except Exception as e:
        print(f"[openmeteo] lat={lat} lon={lon}: {type(e).__name__}: {e}")
        return None


def _c_to_f(c) -> int | None:
    return round(c * 9 / 5 + 32) if c is not None else None


def _consensus(*values) -> dict:
    """Return median + spread + agreement flag across temperature sources."""
    vals = [float(v) for v in values if v is not None]
    if not vals:
        return {"median_f": None, "spread_f": None, "agree": None, "n_sources": 0}
    vals.sort()
    median = statistics.median(vals)
    spread = max(vals) - min(vals)
    return {
        "median_f": round(median, 1),
        "spread_f": round(spread, 1),
        "agree": spread <= 1.0,
        "n_sources": len(vals),
        "values": vals,
    }


def get_metar_peak(station: str) -> dict:
    """Pull raw METAR (aviationweather.gov) — upstream of NWS, most authoritative.
    Returns peak temp °F across today's METAR readings + sample count."""
    try:
        r = requests.get(
            "https://aviationweather.gov/api/data/metar",
            params={"ids": station, "hours": 24, "format": "json"},
            headers={"User-Agent": USER_AGENT},
            timeout=REQ_TIMEOUT,
        )
        r.raise_for_status()
        metars = r.json() or []
        from datetime import datetime, timezone
        local_midnight = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        cutoff_utc_ts = local_midnight.astimezone(timezone.utc).timestamp()
        peaks: list[float] = []
        for m in metars:
            ts = m.get("obsTime")
            temp_c = m.get("temp")
            if ts is None or temp_c is None:
                continue
            if ts < cutoff_utc_ts:
                continue
            peaks.append(round(temp_c * 9 / 5 + 32))
        return {
            "peak_so_far_f": max(peaks) if peaks else None,
            "current_f": peaks[0] if peaks else None,  # METAR list newest first
            "readings_today": len(peaks),
        }
    except Exception as e:
        return {"error": str(e)}


def get_station_obs(station: str) -> dict:
    """Return current temp, wind, conditions, plus peak-so-far and trend from
    the last 12 hours of observations."""
    out: dict = {}
    try:
        r = requests.get(
            f"https://api.weather.gov/stations/{station}/observations/latest",
            headers={"User-Agent": USER_AGENT, "Accept": "application/geo+json"},
            timeout=REQ_TIMEOUT,
        )
        r.raise_for_status()
        props = r.json()["properties"]
        out["temp_f"] = _c_to_f((props.get("temperature") or {}).get("value"))
        wind_speed = (props.get("windSpeed") or {}).get("value")
        out["wind_mph"] = round(wind_speed * 0.621371) if wind_speed is not None else None
        out["wind_dir_deg"] = (props.get("windDirection") or {}).get("value")
        out["conditions"] = props.get("textDescription")
        out["observed_at"] = props.get("timestamp")
    except Exception as e:
        out["error_latest"] = str(e)

    # 12 hours of history for peak-so-far + trend
    try:
        # NWS reports every ~5 min, so 24 records = only ~2 hours.
        # Use a higher limit so we actually cover the full ~24 hours of day data.
        r = requests.get(
            f"https://api.weather.gov/stations/{station}/observations",
            params={"limit": 500},
            headers={"User-Agent": USER_AGENT, "Accept": "application/geo+json"},
            timeout=REQ_TIMEOUT,
        )
        r.raise_for_status()
        features = r.json().get("features") or []
        # Filter to TODAY's observations only (local-system date). Pulling
        # "last 24h" leaks yesterday's peak heating into the signal and breaks
        # the matrix's "peak vs box" check before today's peak has happened.
        from datetime import datetime, timezone, timedelta
        # Use system local midnight as the cutoff. Most US stations are within
        # 6h of UTC so observations from today UTC are also today local for our
        # use case. If we run before noon UTC, "today" hasn't really started.
        local_midnight = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        cutoff_utc = local_midnight.astimezone(timezone.utc)
        readings: list[tuple[str, int]] = []
        for f in features:
            p = f.get("properties") or {}
            ts = p.get("timestamp", "")
            try:
                ts_dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
                if ts_dt < cutoff_utc:
                    continue
            except Exception:
                continue
            t_f = _c_to_f((p.get("temperature") or {}).get("value"))
            if t_f is not None:
                readings.append((ts, t_f))
        if readings:
            readings.sort()
            peak_ts, peak = max(readings, key=lambda x: x[1])
            out["peak_so_far_f"] = peak
            out["peak_so_far_time"] = peak_ts
            out["readings_today"] = len(readings)
            # Trend: last 3 readings
            tail = readings[-3:]
            if len(tail) >= 2:
                first_t = tail[0][1]
                last_t = tail[-1][1]
                out["trend_last_3_obs_f"] = last_t - first_t
    except Exception as e:
        out["error_history"] = str(e)

    return out


def main() -> int:
    out = {
        "captured_at": datetime.now().isoformat(timespec="seconds"),
        "cities": {},
    }

    # Optionally pull live Kalshi snapshot for implied-forecast comparison.
    kalshi_snap_path = REPORTS_ROOT / date.today().isoformat() / "kalshi-prices.json"
    kalshi_data = None
    if kalshi_snap_path.exists():
        try:
            import json as _json
            kalshi_data = _json.loads(kalshi_snap_path.read_text(encoding="utf-8"))
        except Exception:
            kalshi_data = None

    for name, (station, lat, lon) in CITIES.items():
        print(f"[fetch] {name:<15} {station}")
        nws_high, nws_text, hourly = get_nws_high(lat, lon)
        om_high = get_openmeteo_high(lat, lon)
        obs = get_station_obs(station)
        metar = get_metar_peak(station)
        kalshi_implied = None
        if kalshi_data:
            ci = ((kalshi_data.get("by_city") or {}).get(name) or {}).get("implied_forecast")
            if ci:
                kalshi_implied = ci.get("ev_f") or ci.get("mode_f")

        # Derive a "gap to forecast" signal — if peak-so-far is already much
        # below forecast and we're past peak heating, the box may miss.
        peak_so_far = obs.get("peak_so_far_f")
        gap_to_forecast = None
        if peak_so_far is not None and nws_high is not None:
            gap_to_forecast = nws_high - peak_so_far

        out["cities"][name] = {
            "station": station,
            "lat": lat,
            "lon": lon,
            "nws_high_f": nws_high,
            "nws_text": nws_text,
            "openmeteo_high_f": om_high,
            "nws_minus_om": (nws_high - om_high)
                if (nws_high is not None and om_high is not None) else None,
            "nws_hourly_next_6h": hourly,
            "station_obs": obs,
            "metar_direct": metar,
            "kalshi_implied_f": kalshi_implied,
            "peak_so_far_minus_nws_forecast": -gap_to_forecast if gap_to_forecast is not None else None,
            # consensus_peak: median across 4 sources (NWS obs + METAR + OM + Kalshi-implied)
            "consensus_peak_f": _consensus(
                obs.get("peak_so_far_f"),
                metar.get("peak_so_far_f"),
                om_high,
                kalshi_implied,
            ),
        }

    today_dir = REPORTS_ROOT / date.today().isoformat()
    today_dir.mkdir(parents=True, exist_ok=True)
    out_path = today_dir / "forecast-check.json"
    out_path.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(f"\n[ok] Wrote {out_path}")

    # Also APPEND a compact per-city snapshot to a history file so we can replay
    # how readings evolved through the day.
    history_path = today_dir / "forecast-history.jsonl"
    captured = out["captured_at"]
    with history_path.open("a", encoding="utf-8") as f:
        for city, data in out["cities"].items():
            obs = data.get("station_obs") or {}
            hourly = data.get("nws_hourly_next_6h") or {}
            cons = data.get("consensus_peak_f") or {}
            row = {
                "ts": captured,
                "city": city,
                "nws_high_f": data.get("nws_high_f"),
                "om_high_f": data.get("openmeteo_high_f"),
                "metar_high_f": data.get("metar_high_f"),
                "kalshi_implied_f": data.get("kalshi_implied_f"),
                "consensus_median_f": cons.get("median_f"),
                "consensus_spread_f": cons.get("spread_f"),
                "peak_so_far_f": obs.get("peak_so_far_f"),
                "current_temp_f": obs.get("temp_f"),
                "trend_last_3_obs_f": obs.get("trend_last_3_obs_f"),
                # Full hourly array — backtest needs trajectory not just max
                "next_6h_max_f": hourly.get("next_6h_max_f"),
                "next_6h_min_f": hourly.get("next_6h_min_f"),
                "temps_next_6h": hourly.get("temps_next_6h"),
                "nws_minus_om": data.get("nws_minus_om"),
            }
            f.write(json.dumps(row) + "\n")
    print(f"[ok] Appended history -> {history_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
