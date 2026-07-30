"""
depth_probe.py

One-shot capacity probe: how much SIZE do the strategies on the board actually
support? EV per contract is meaningless without contracts available.

Two measurements:
  1. LIVE BOOK DEPTH (taker capacity): for open weather buckets in the
     peak-detector trade band (25-93c ask), contracts buyable within 2c of the
     best ask right now. This caps a taker entry per signal.
  2. TRADED FLOW (maker capacity): from the kalshi_history cache, average
     lifetime traded volume per market. A resting maker order only fills out
     of this flow; assume capturing ~20% of a market's flow is aggressive.

Output: C:\\Reports\\PurpleSalmon\\depth-report.md with ceiling $/week per
strategy. Read-only, $0.
"""

from __future__ import annotations

import json
import statistics
from datetime import datetime
from pathlib import Path

from kalshi_history_puller import CITIES, _get, _to_ts
from structural_short_logger import top_of_book

REPORTS = Path(r"C:\Reports\PurpleSalmon")
HISTORY = REPORTS / "kalshi_history"
REPORT = REPORTS / "depth-report.md"

PEAK_BAND = (25, 93)          # peak detector buys in roughly this ask range
MAKER_FLOW_SHARE = 0.20       # aggressive share of a market's flow for a maker
STRUCTURAL_SERIES = ["KXTRUFTSA", "KXAAAGASD", "KXUSDJPY", "KXEURUSD",
                     "KXSPOTIFYD", "KXSPOTIFYGLOBALD", "KXTNOTED"]


def live_weather_depth() -> list[dict]:
    rows = []
    for city, series in CITIES.items():
        d = _get("/markets", {"series_ticker": series, "status": "open",
                              "limit": 100})
        for m in (d or {}).get("markets", []):
            if m.get("floor_strike") is None or m.get("cap_strike") is None:
                continue
            bid, ask, depth = top_of_book(m["ticker"])
            if ask is None or not (PEAK_BAND[0] <= ask <= PEAK_BAND[1]):
                continue
            rows.append({"city": city, "ticker": m["ticker"], "ask_c": ask,
                         "bid_c": bid, "depth": depth})
    return rows


def cached_flow(series_list: list[str]) -> dict[str, list[float]]:
    """Lifetime traded volume per market, by series, from the history cache."""
    out: dict[str, list[float]] = {}
    for series in series_list:
        sdir = HISTORY / series
        if not sdir.is_dir():
            continue
        vols = []
        for f in sdir.glob("*.json"):
            try:
                rec = json.loads(f.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                continue
            for m in rec.get("markets", []):
                # /markets stopped populating `volume`; sum the candles instead.
                v = m.get("volume") or sum(
                    float(c.get("volume_fp") or 0) for c in m.get("candles", []))
                if v:
                    vols.append(float(v))
        if vols:
            out[series] = vols
    return out


def stats_line(label: str, vals: list[float], unit: str = "contracts") -> str:
    if not vals:
        return f"- {label}: no data"
    vals = sorted(vals)
    return (f"- {label}: n={len(vals)}  ·  median {vals[len(vals) // 2]:.0f} {unit}  "
            f"·  mean {statistics.mean(vals):.0f}  ·  p10/p90 "
            f"{vals[len(vals) // 10]:.0f}/{vals[(len(vals) * 9) // 10]:.0f}")


def main() -> int:
    print("[1/2] probing live weather books...")
    live = live_weather_depth()
    depths = [r["depth"] for r in live]

    print("[2/2] computing traded flow from cache...")
    weather_flow = cached_flow(sorted(set(CITIES.values())))
    struct_flow = cached_flow(STRUCTURAL_SERIES)
    weather_vols = [v for vols in weather_flow.values() for v in vols]

    # Ceilings. Peak: ~3 quality signals/day (edge band), taker, depth-capped,
    # ~+5c/contract. Structural short: maker fills out of flow, ~+1.5c cons.
    med_depth = sorted(depths)[len(depths) // 2] if depths else 0
    peak_day = 3 * med_depth * 0.05
    med_wx_flow = (sorted(weather_vols)[len(weather_vols) // 2]
                   if weather_vols else 0)

    lines = [
        "# Depth & Capacity Probe",
        "",
        f"Generated {datetime.now().isoformat(timespec='seconds')}  ·  "
        f"live weather buckets in {PEAK_BAND[0]}-{PEAK_BAND[1]}¢: {len(live)}",
        "",
        "## 1. Live taker depth (peak-detector entries)",
        "",
        stats_line("contracts within 2¢ of ask", depths),
        "",
        f"Peak ceiling estimate: 3 signals/day × median depth {med_depth:.0f} × "
        f"+5¢ ≈ **${peak_day:.0f}/day** (${peak_day * 7:.0f}/week) taker-only, "
        "before our own impact. Maker entries can exceed this by joining flow.",
        "",
        "## 2. Traded flow per market (maker capacity)",
        "",
        stats_line("weather bucket lifetime volume", weather_vols),
    ]
    for series, vols in sorted(struct_flow.items()):
        lines.append(stats_line(f"{series} lifetime volume/market", vols))
    lines += [
        "",
        f"Structural-short ceiling: median weather-bucket flow {med_wx_flow:.0f} "
        f"× {MAKER_FLOW_SHARE:.0%} share × ~+1.5¢ cons EV ≈ "
        f"**${med_wx_flow * MAKER_FLOW_SHARE * 0.015:.2f}/market-day**; "
        "multiply by qualifying markets/day (~20-80) for the basket ceiling.",
        "",
        "Live-book snapshot rows: depth-probe-rows.jsonl",
    ]
    REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    with (REPORTS / "depth-probe-rows.jsonl").open("w", encoding="utf-8") as f:
        for r in live:
            f.write(json.dumps(r) + "\n")
    print(f"[ok] report -> {REPORT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
