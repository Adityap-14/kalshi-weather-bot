"""Probe Kalshi for today's weather markets + full market detail."""
import json
import requests

BASE = "https://api.elections.kalshi.com/trade-api/v2"
CITIES_3 = ["CHI", "HOU", "SFO", "ATL", "AUS", "DAL", "DEN", "MIA", "MSP",
            "NYC", "OKC", "PHL", "PHX", "SAT", "SEA", "DCA", "LAS", "LAX", "NO", "BOS"]


def all_fields_one(ticker: str) -> None:
    r = requests.get(f"{BASE}/markets/{ticker}", timeout=10)
    if r.status_code != 200:
        print(f"{ticker} HTTP {r.status_code}")
        return
    m = r.json().get("market") or {}
    print(f"--- {ticker} ---")
    for k in [
        "ticker", "title", "status", "close_time",
        "yes_bid", "yes_ask", "no_bid", "no_ask",
        "last_price", "previous_yes_bid", "previous_yes_ask",
        "volume", "volume_24h", "open_interest",
        "rules_primary",
    ]:
        v = m.get(k)
        if isinstance(v, str) and len(v) > 100:
            v = v[:100] + "..."
        print(f"  {k}: {v}")


def list_today(city3: str) -> None:
    """Find markets for any open box for this city."""
    r = requests.get(
        f"{BASE}/markets",
        params={"series_ticker": f"KXHIGH{city3}", "status": "open", "limit": 30},
        timeout=10,
    )
    if r.status_code != 200 or not r.json().get("markets"):
        return
    print(f"\n{city3}: open markets")
    for m in r.json()["markets"]:
        bid = m.get("yes_bid")
        ask = m.get("yes_ask")
        last = m.get("last_price")
        vol = m.get("volume_24h")
        print(f"  {m.get('ticker'):<35} bid={bid} ask={ask} last={last} vol24={vol}  close={m.get('close_time','')[:16]}")


if __name__ == "__main__":
    # Detail probe on one ticker we already saw
    all_fields_one("KXHIGHCHI-26MAY16-B87.5")
    # List all open weather markets per city
    for c in CITIES_3:
        list_today(c)
