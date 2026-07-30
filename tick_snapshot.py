"""Per-tick deterministic snapshot for backtest replay.

Captures everything the bot saw at this pipeline tick into a single file.
Given the snapshot, replay can produce identical decisions every time —
no more "I think this happened."

Output: appended to C:\\Reports\\PurpleSalmon\\<today>\\tick-history.jsonl

Schema per line:
{
  "ts": "2026-05-20T09:14:31",
  "balance_dollars": 6.55,
  "portfolio_value_dollars": 0.59,
  "open_positions": [{ticker, fp, fill_price_c, current_bid, current_ask}, ...],
  "decisions": [{city, action, score, threshold, v7, tier, box, breakdown}, ...],
  "kalshi_snapshot_count": 50,
  "consensus_per_city": {city: {nws, om, kalshi, metar, median, spread}},
  "obs_per_city": {city: {peak_so_far_f, current_temp_f, trend}},
  "hourly_per_city": {city: {next_6h_max, temps_6h: [...]}},
  "overrides_active": {global: [...], per_city: {...}}
}
"""
import json
from datetime import date as _date, datetime
from pathlib import Path

REPORTS = Path(r"C:\Reports\PurpleSalmon")


def safe_load_json(p: Path) -> dict | list:
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def main() -> int:
    today_dir = REPORTS / _date.today().isoformat()
    if not today_dir.exists():
        print("no today_dir")
        return 0

    # Load everything
    decisions = safe_load_json(today_dir / "decisions.json") or {}
    kalshi_prices = safe_load_json(today_dir / "kalshi-prices.json") or {}
    forecast = safe_load_json(today_dir / "forecast-check.json") or {}
    overrides = safe_load_json(today_dir / "maxwell-overrides.json") or {}

    # Get current account state from Kalshi
    balance_dollars = None
    portfolio_value_dollars = None
    open_positions = []
    try:
        from kalshi_auth import KalshiClient
        c = KalshiClient()
        b = c.get_balance() or {}
        balance_dollars = (b.get("balance") or 0) / 100
        portfolio_value_dollars = (b.get("portfolio_value") or 0) / 100
        pos_resp = c.get_positions() or {}
        kalshi_by_ticker = (kalshi_prices.get("by_ticker") or {})
        for p in pos_resp.get("market_positions") or []:
            fp = float(p.get("position_fp") or 0)
            if fp == 0:
                continue
            tkr = p.get("ticker")
            km = kalshi_by_ticker.get(tkr) or {}
            open_positions.append({
                "ticker": tkr,
                "fp": fp,
                "exposure_dollars": float(p.get("market_exposure_dollars") or 0),
                "realized_pl": float(p.get("realized_pnl_dollars") or 0),
                "current_bid": km.get("yes_bid_cents"),
                "current_ask": km.get("yes_ask_cents"),
                "current_last": km.get("last_price_cents"),
            })
    except Exception as e:
        print(f"[warn] kalshi state fetch failed: {e}")

    # Decisions snapshot (just the structured part)
    decisions_compact = []
    for p in decisions.get("positions") or []:
        decisions_compact.append({
            "city": p.get("city"),
            "action": p.get("action"),
            "score": p.get("score"),
            "threshold": p.get("threshold"),
            "v7": p.get("pdf_v7_confidence"),
            "tier": p.get("margin_tier"),
            "box_floor_f": p.get("box_floor_f"),
            "box_ceiling_f": p.get("box_ceiling_f"),
            "size_dollars": p.get("size_dollars"),
            "hard_block_reason": p.get("hard_block_reason"),
            "breakdown": p.get("breakdown"),
        })

    # Per-city forecast condensed
    consensus_per_city: dict[str, dict] = {}
    obs_per_city: dict[str, dict] = {}
    hourly_per_city: dict[str, dict] = {}
    for city, cdata in (forecast.get("cities") or {}).items():
        cons = cdata.get("consensus_peak_f") or {}
        obs = cdata.get("station_obs") or {}
        hourly = cdata.get("nws_hourly_next_6h") or {}
        consensus_per_city[city] = {
            "nws": cdata.get("nws_high_f"),
            "om": cdata.get("openmeteo_high_f"),
            "kalshi": cdata.get("kalshi_implied_f"),
            "metar": cdata.get("metar_high_f"),
            "median": cons.get("median_f"),
            "spread": cons.get("spread_f"),
        }
        obs_per_city[city] = {
            "peak_so_far_f": obs.get("peak_so_far_f"),
            "current_temp_f": obs.get("temp_f"),
            "trend_last_3_obs_f": obs.get("trend_last_3_obs_f"),
        }
        hourly_per_city[city] = {
            "next_6h_max": hourly.get("next_6h_max_f"),
            "next_6h_min": hourly.get("next_6h_min_f"),
            "temps_6h": hourly.get("temps_next_6h"),
        }

    snapshot = {
        "ts": datetime.now().isoformat(timespec="seconds"),
        "balance_dollars": balance_dollars,
        "portfolio_value_dollars": portfolio_value_dollars,
        "open_positions": open_positions,
        "decisions": decisions_compact,
        "kalshi_snapshot_count": len(kalshi_prices.get("by_ticker") or {}),
        "consensus_per_city": consensus_per_city,
        "obs_per_city": obs_per_city,
        "hourly_per_city": hourly_per_city,
        "overrides_active": {
            "global_alerts": overrides.get("global_alerts") or [],
            "per_city": overrides.get("per_city") or {},
        },
    }

    out_path = today_dir / "tick-history.jsonl"
    with out_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(snapshot) + "\n")
    print(f"[ok] Appended tick snapshot to {out_path}")
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
