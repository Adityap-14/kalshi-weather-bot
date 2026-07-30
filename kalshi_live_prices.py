"""
kalshi_live_prices.py

Pulls live Kalshi weather market prices directly from Kalshi's public v1
endpoint — no API key required.

Endpoint: https://api.elections.kalshi.com/v1/events/{EVENT_TICKER}
Event tickers follow KXHIGH{CITY3}-{YYMMM}{DD}, e.g. KXHIGHCHI-26MAY15.

Output: C:\\Reports\\PurpleSalmon\\<today>\\kalshi-prices.json with structured
per-market live bid/ask/last/volume/movement-vs-yesterday.
"""

import json
import sys
from datetime import date, datetime
from pathlib import Path

import requests

BASE = "https://api.elections.kalshi.com"
REPORTS_ROOT = Path(r"C:\Reports\PurpleSalmon")
REQ_TIMEOUT = 10

# City → Kalshi series ticker (discovered via v2/series listing).
# Kalshi's naming is inconsistent: some use KXHIGH+CODE, others KXHIGHT+CODE.
CITY_TO_SERIES: dict[str, str] = {
    "Atlanta":       "KXHIGHTATL",
    "Austin":        "KXHIGHAUS",
    "Boston":        "KXHIGHTBOS",
    "Chicago":       "KXHIGHCHI",
    "Dallas":        "KXHIGHTDAL",
    "DC":            "KXHIGHTDC",
    "Denver":        "KXHIGHDEN",
    "Houston":       "KXHIGHTHOU",
    "Las Vegas":     "KXHIGHTLV",
    "LA":            "KXHIGHLAX",
    "Miami":         "KXHIGHMIA",
    "Minneapolis":   "KXHIGHTMIN",
    "New Orleans":   "KXHIGHTNOLA",
    "NYC":           "KXHIGHNY",
    "OKC":           "KXHIGHTOKC",
    "Philadelphia":  "KXHIGHPHIL",
    "Phoenix":       "KXHIGHTPHX",
    "San Antonio":   "KXHIGHTSATX",
    "San Francisco": "KXHIGHTSFO",
    "Seattle":       "KXHIGHTSEA",
}

MONTH_ABBR = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN",
              "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]


def event_ticker(series: str, d: date) -> str:
    yy = d.strftime("%y")
    return f"{series}-{yy}{MONTH_ABBR[d.month - 1]}{d.day:02d}"


def fetch_event(event_tkr: str) -> dict | None:
    try:
        r = requests.get(
            f"{BASE}/v1/events/{event_tkr}",
            timeout=REQ_TIMEOUT,
            headers={"Accept": "application/json"},
        )
        if r.status_code == 429:
            print(f"[rate-limit] {event_tkr} — Kalshi 429; downstream will see this market as missing")
            return None
        if r.status_code != 200:
            print(f"[http {r.status_code}] {event_tkr}")
            return None
        return r.json()
    except Exception as e:
        print(f"[fetch_event] {event_tkr}: {type(e).__name__}: {e}")
        return None


def normalize_market(m: dict) -> dict:
    """Pull only the fields the agent / watcher / dashboard need."""
    return {
        "ticker": m.get("ticker_name") or m.get("ticker"),
        "title": m.get("title"),
        "sub_title": m.get("sub_title"),
        "strike_type": m.get("strike_type"),
        "cap_strike": m.get("cap_strike"),
        "floor_strike": m.get("floor_strike"),
        "yes_bid_cents": m.get("yes_bid"),
        "yes_ask_cents": m.get("yes_ask"),
        "no_bid_cents": m.get("no_bid"),
        "no_ask_cents": m.get("no_ask"),
        "last_price_cents": m.get("last_price"),
        "previous_day_price_cents": m.get("previous_day_price"),
        "previous_hour_price_cents": m.get("previous_hour_price"),
        "yes_bid_dollars": m.get("yes_bid_dollars"),
        "yes_ask_dollars": m.get("yes_ask_dollars"),
        "last_price_dollars": m.get("last_price_dollars"),
        "volume": m.get("volume"),
        "recent_volume": m.get("recent_volume"),
        "open_interest": m.get("open_interest"),
        "status": m.get("status"),
        "close_date": m.get("close_date"),
    }


def main() -> int:
    # Capture date ONCE at start so a midnight-crossing run doesn't mix
    # today's folder with tomorrow's event tickers.
    today = date.today()
    today_dir = REPORTS_ROOT / today.isoformat()
    today_dir.mkdir(parents=True, exist_ok=True)

    out: dict = {
        "captured_at": datetime.now().isoformat(timespec="seconds"),
        "by_city": {},
        "by_ticker": {},
    }

    for city, series in CITY_TO_SERIES.items():
        ev = event_ticker(series, today)
        data = fetch_event(ev)
        if not data:
            print(f"[miss] {city:<14} {ev} (no data)")
            continue
        event_obj = data.get("event") or data
        markets = event_obj.get("markets") or data.get("markets") or []
        norm = [normalize_market(m) for m in markets]

        # Derive Kalshi's implied forecast for the day's high from B-markets.
        # The B-market with the highest yes_ask = market's modal forecast.
        # Expected value = ask-weighted average of box midpoints.
        bs = [
            m for m in norm
            if m.get("strike_type") == "between"
            and m.get("floor_strike") is not None
            and m.get("cap_strike") is not None
        ]
        implied = None
        if bs:
            best = max(bs, key=lambda m: (m.get("yes_ask_cents") or m.get("last_price_cents") or 0))
            mode_f = (float(best["floor_strike"]) + float(best["cap_strike"])) / 2
            weights = [(m.get("yes_ask_cents") or m.get("last_price_cents") or 0) for m in bs]
            total_w = sum(weights)
            ev_f = None
            if total_w > 0:
                ev_f = round(
                    sum(((float(m["floor_strike"]) + float(m["cap_strike"])) / 2) * w
                        for m, w in zip(bs, weights)) / total_w,
                    1,
                )
            implied = {
                "mode_f": mode_f,
                "ev_f": ev_f,
                "best_ticker": best.get("ticker"),
                "best_ask_cents": best.get("yes_ask_cents"),
            }
        out["by_city"][city] = {
            "event_ticker": ev,
            "markets": norm,
            "implied_forecast": implied,
        }
        for m in norm:
            if m["ticker"]:
                out["by_ticker"][m["ticker"]] = m
        n_with_prices = sum(
            1 for m in norm
            if m["yes_bid_cents"] is not None or m["yes_ask_cents"] is not None
        )
        print(
            f"[ok ] {city:<14} {ev} — {len(norm)} markets, "
            f"{n_with_prices} priced"
        )

    out_path = today_dir / "kalshi-prices.json"
    out_path.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(f"\n[final] {len(out['by_ticker'])} markets total")
    print(f"[ok] {out_path}")

    # Append per-tick history of every market we know about, so we can replay
    # bid/ask/last/volume evolution intra-day.
    history_path = today_dir / "kalshi-history.jsonl"
    captured = out["captured_at"]
    with history_path.open("a", encoding="utf-8") as f:
        for ticker, m in out["by_ticker"].items():
            row = {
                "ts": captured,
                "ticker": ticker,
                "yes_bid_cents": m.get("yes_bid_cents"),
                "yes_ask_cents": m.get("yes_ask_cents"),
                "last_price_cents": m.get("last_price_cents"),
                "volume": m.get("volume"),
                "recent_volume": m.get("recent_volume"),
            }
            f.write(json.dumps(row) + "\n")
    print(f"[ok] Appended history -> {history_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
