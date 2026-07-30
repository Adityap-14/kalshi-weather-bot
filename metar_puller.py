"""Pull free historical intraday station temps (METAR/ASOS) for nowcast backtests.

Source: Iowa State Mesonet ASOS archive (public, free). 5-minute air temp (tmpf)
in UTC so it aligns directly with the Kalshi candle timestamps.

Output: C:\\Reports\\PurpleSalmon\\metar\\{city}.json = {city, station, obs:[[ts,tmpf],...]}
Resumable (skips cached cities).
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

OUT = Path(r"C:\Reports\PurpleSalmon\metar")
URL = "https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py"

# city -> ASOS id (NWS station minus the leading K)
STATIONS = {
    "Atlanta": "ATL", "Austin": "AUS", "Boston": "BOS", "Chicago": "ORD",
    "Dallas": "DFW", "DC": "DCA", "Denver": "DEN", "Houston": "IAH",
    "Las Vegas": "LAS", "LA": "LAX", "Miami": "MIA", "Minneapolis": "MSP",
    "New Orleans": "MSY", "NYC": "LGA", "OKC": "OKC", "Philadelphia": "PHL",
    "Phoenix": "PHX", "San Antonio": "SAT", "San Francisco": "SFO", "Seattle": "SEA",
}
# range covering the candle cache (~Mar 30 .. May 29)
START = (2026, 3, 28)
END = (2026, 5, 30)


def pull(station: str) -> list[list]:
    p = {
        "station": station, "data": "tmpf",
        "year1": START[0], "month1": START[1], "day1": START[2],
        "year2": END[0], "month2": END[1], "day2": END[2],
        "tz": "Etc/UTC", "format": "onlycomma", "latlon": "no",
        "missing": "M", "trace": "T",
    }
    r = requests.get(URL, params=p, timeout=90)
    r.raise_for_status()
    obs = []
    for line in r.text.strip().split("\n")[1:]:
        parts = line.split(",")
        if len(parts) < 3:
            continue
        _, valid, tmpf = parts[0], parts[1], parts[2]
        if tmpf in ("M", "T", ""):
            continue
        try:
            ts = int(datetime.strptime(valid, "%Y-%m-%d %H:%M")
                     .replace(tzinfo=timezone.utc).timestamp())
            obs.append([ts, float(tmpf)])
        except ValueError:
            continue
    obs.sort()
    return obs


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for city, station in STATIONS.items():
        cache = OUT / f"{city}.json"
        if cache.exists():
            print(f"  {city}: cached, skip")
            continue
        try:
            obs = pull(station)
        except Exception as e:  # noqa: BLE001
            print(f"  {city} ({station}): ERROR {e}")
            continue
        cache.write_text(json.dumps({"city": city, "station": station, "obs": obs}),
                         encoding="utf-8")
        print(f"  {city} ({station}): {len(obs)} obs")
        time.sleep(0.5)
    print(f"Done. Cache: {OUT}")


if __name__ == "__main__":
    main()
