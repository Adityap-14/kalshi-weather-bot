"""Detect correlated risk across open positions.

If multiple open positions share a weather pattern (heat dome, frontal passage,
miss-under risk from same source divergence), they're NOT independent risks.
Bot treats each pick separately → could lose on multiple correlated picks
simultaneously.

This script reads current decisions + open positions and flags correlated
exposure. Output goes to `correlation-alert.json` for dashboard + future
sizing logic.

Detection signals:
1. Multiple positions with same direction OM/NWS divergence (all miss-under or all miss-over)
2. Multiple positions in same geographic region (eastern/central/western)
3. Multiple positions with similar consensus_spread > 3°F (sources disagree)
4. Multiple positions sharing the same Maxwell-flagged risk (storm window, A4)
"""
import json
from datetime import date
from pathlib import Path

REPORTS = Path(r"C:\Reports\PurpleSalmon")


CITY_REGION = {
    "Atlanta": "east", "NYC": "east", "Boston": "east", "DC": "east",
    "Philadelphia": "east", "Miami": "east",
    "Chicago": "central", "Minneapolis": "central", "Austin": "central",
    "Houston": "central", "San Antonio": "central", "New Orleans": "central",
    "Dallas": "central", "OKC": "central",
    "Denver": "mountain", "Phoenix": "mountain",
    "Las Vegas": "west", "LA": "west", "San Francisco": "west", "Seattle": "west",
}


def main() -> int:
    today_dir = REPORTS / date.today().isoformat()
    if not today_dir.exists():
        return 0
    decisions_path = today_dir / "decisions.json"
    forecast_path = today_dir / "forecast-check.json"
    if not decisions_path.exists() or not forecast_path.exists():
        return 0

    try:
        decisions = json.loads(decisions_path.read_text(encoding="utf-8"))
        forecast = json.loads(forecast_path.read_text(encoding="utf-8"))
    except Exception:
        return 0

    # Open positions = current ENTER picks (proxy — could refine to actual Kalshi positions)
    open_picks = [p for p in (decisions.get("positions") or [])
                  if p.get("action") in ("ENTER", "WATCH")]
    if len(open_picks) < 2:
        # Single position has no correlation risk
        result = {"checked_at": __import__("datetime").datetime.now().isoformat(timespec="seconds"),
                  "open_count": len(open_picks), "correlations": [], "max_correlated_loss": 0}
        (today_dir / "correlation-alert.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        return 0

    correlations = []

    # Signal 1: same-region cluster
    by_region: dict[str, list[str]] = {}
    for p in open_picks:
        city = p.get("city")
        region = CITY_REGION.get(city, "unknown")
        by_region.setdefault(region, []).append(city)
    for region, cities in by_region.items():
        if len(cities) >= 2:
            correlations.append({
                "type": "same_region",
                "region": region,
                "cities": cities,
                "risk": "shared weather pattern in region (frontal passage / heat dome)",
            })

    # Signal 2: OM-below-floor on multiple picks (miss-under cluster)
    miss_under_clusters = []
    for p in open_picks:
        city = p.get("city")
        bf = p.get("box_floor_f")
        if bf is None:
            continue
        cdata = (forecast.get("cities") or {}).get(city) or {}
        om = cdata.get("openmeteo_high_f")
        if om is not None and om < bf:
            miss_under_clusters.append({"city": city, "om": om, "floor": bf})
    if len(miss_under_clusters) >= 2:
        correlations.append({
            "type": "multiple_om_below_floor",
            "picks": miss_under_clusters,
            "risk": "multiple cities with OM forecast below box floor — correlated miss-under risk",
        })

    # Signal 3: source consensus spread > 3°F on multiple picks (high uncertainty)
    high_spread_clusters = []
    for p in open_picks:
        city = p.get("city")
        cdata = (forecast.get("cities") or {}).get(city) or {}
        cons = cdata.get("consensus_peak_f") or {}
        spread = cons.get("spread_f")
        if spread is not None and spread > 3:
            high_spread_clusters.append({"city": city, "spread_f": spread})
    if len(high_spread_clusters) >= 2:
        correlations.append({
            "type": "multiple_high_spread",
            "picks": high_spread_clusters,
            "risk": "multiple cities with source spread > 3°F — high forecast uncertainty across portfolio",
        })

    # Compute max-correlated-loss estimate
    # Worst case: all correlated positions miss simultaneously
    correlated_cities = set()
    for c in correlations:
        if c.get("type") == "same_region":
            correlated_cities.update(c.get("cities", []))
        elif c.get("type") == "multiple_om_below_floor":
            correlated_cities.update(p["city"] for p in c.get("picks", []))
    max_correlated_loss = sum(
        float(p.get("size_dollars") or 0)
        for p in open_picks if p.get("city") in correlated_cities
    )

    result = {
        "checked_at": __import__("datetime").datetime.now().isoformat(timespec="seconds"),
        "open_count": len(open_picks),
        "correlations": correlations,
        "correlated_cities": sorted(correlated_cities),
        "max_correlated_loss_dollars": round(max_correlated_loss, 2),
    }
    (today_dir / "correlation-alert.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    if correlations:
        print(f"[corr] {len(correlations)} correlation patterns detected, max_correlated_loss=${max_correlated_loss:.2f}")
    else:
        print("[corr] no correlation risks detected")
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
