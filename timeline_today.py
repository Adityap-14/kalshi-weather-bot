"""
timeline_today.py

Parses today's pavlov-scan.txt (all ~130 scans) and builds a per-city
historical timeline of:
  - BOX COST cents (Kalshi cost evolution)
  - MARGIN cents
  - ACTUAL HIGH °F
  - NWS DIVERGENCE °F
  - status (RECOMMENDED / WATCHING / REMOVED)

Output: prints a clean table per city. Also writes
C:\\Reports\\PurpleSalmon\\<today>\\timeline.json with structured data.
"""

import json
import re
import sys
from datetime import date
from pathlib import Path

REPORTS_ROOT = Path(r"C:\Reports\PurpleSalmon")


def parse_pavlov_scan(text: str) -> list[dict]:
    """Returns list of {timestamp, cities: {city: {...}}}."""
    out: list[dict] = []
    # Each scan block starts with === header containing the timestamp
    blocks = re.split(r"={70,}\s*\n\[([^\]]+)\]\s*\n={70,}", text)
    # blocks[0] is preamble, then [ts, body, ts, body, ...]
    for i in range(1, len(blocks), 2):
        ts = blocks[i].strip()
        body = blocks[i + 1] if i + 1 < len(blocks) else ""
        cities: dict[str, dict] = {}

        # The POSITIONS section has per-city detail blocks
        if "POSITIONS" in body:
            positions_text = body.split("POSITIONS", 1)[1]
            # Each city block starts with "  <City> · <strategy> · <status> · <conf>%"
            # Then indented lines below
            city_blocks = re.split(r"\n\s{2}([^\n·]+?)\s+·\s+", positions_text)
            # Skip first chunk (before first city)
            for j in range(1, len(city_blocks), 2):
                city = city_blocks[j].strip()
                block = city_blocks[j + 1] if j + 1 < len(city_blocks) else ""
                # Extract values via regex
                cents = lambda s, k: int(s.group(1)) if (s := re.search(rf"{k}:\s*(\d+)¢", block)) else None
                degs = lambda s, k: float(s.group(1)) if (s := re.search(rf"{k}:\s*(-?\d+(?:\.\d+)?)\s*°", block)) else None
                cities[city] = {
                    "box_cost_cents": cents(None, "Box Cost"),
                    "margin_cents": cents(None, "Margin"),
                    "actual_high_f": degs(None, "Actual High"),
                    "nws_div_f": degs(None, "NWS Div"),
                }
        out.append({"ts": ts, "cities": cities})
    return out


def main() -> int:
    today_dir = REPORTS_ROOT / date.today().isoformat()
    scan_text = (today_dir / "pavlov-scan.txt").read_text(encoding="utf-8")
    snapshots = parse_pavlov_scan(scan_text)
    print(f"Parsed {len(snapshots)} scans today\n")

    # Reorganize: per city, list of timestamped records
    by_city: dict[str, list[dict]] = {}
    for snap in snapshots:
        for city, data in (snap["cities"] or {}).items():
            by_city.setdefault(city, []).append({"ts": snap["ts"], **data})

    # Save full timeline JSON
    out_path = today_dir / "timeline.json"
    out_path.write_text(json.dumps(by_city, indent=2), encoding="utf-8")
    print(f"[ok] full timeline -> {out_path}\n")

    # Pretty print summary for cities we actually traded today
    interesting = ["Austin", "Houston", "New Orleans", "OKC", "San Francisco",
                   "Chicago", "Philadelphia"]
    for city in interesting:
        if city not in by_city:
            continue
        records = by_city[city]
        # Only show records that actually have data
        records = [r for r in records if r.get("box_cost_cents") is not None]
        if not records:
            continue
        print(f"\n=== {city} ({len(records)} data points) ===")
        # Show first, every ~hour-ish (every 6 records ≈ 1 hour at 10min cadence), last
        sampled = []
        step = max(1, len(records) // 8)
        for i in range(0, len(records), step):
            sampled.append(records[i])
        if sampled[-1] is not records[-1]:
            sampled.append(records[-1])
        print(f"  {'time':<19} | {'cost':>5} | {'margin':>7} | {'actual':>7} | {'div':>5}")
        for r in sampled:
            t = r["ts"][:19] if len(r["ts"]) >= 19 else r["ts"]
            cost = f"{r.get('box_cost_cents','?')}¢"
            mar = f"{r.get('margin_cents','?')}¢"
            act = f"{r.get('actual_high_f','?')}°F" if r.get("actual_high_f") is not None else "—"
            div = f"{r.get('nws_div_f','?')}°F" if r.get("nws_div_f") is not None else "—"
            print(f"  {t:<19} | {cost:>5} | {mar:>7} | {act:>7} | {div:>5}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
