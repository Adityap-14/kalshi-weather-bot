"""
structural_tail_sell.py

Tail-sell backtest for the NON-weather calibration-scan leaders. Same trade as
tail_sell_backtest.py (sell YES on cheap buckets; taker-at-bid vs maker-at-ask
with opti/cons fills; ¼ maker fee), but the snapshot is taken HOURS_BEFORE_CLOSE
before each market's close (these series have varied local schedules, unlike
the weather 14:00 UTC convention). Matches the calibration scan's price read.

Also reports the AAA-gas-style inversion: buying the 81-95¢ favorites.

Reads:  C:\\Reports\\PurpleSalmon\\kalshi_history\\{series}\\  (from
        structural_history_puller.py)
Writes: C:\\Reports\\PurpleSalmon\\structural-tail-sell-report.md
Read-only. $0.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import json

from tail_sell_backtest import (
    HISTORY, band_stats, cents, fmt_row, is_interior, snapshot_candle,
)
from structural_history_puller import SERIES

REPORT = Path(r"C:\Reports\PurpleSalmon\structural-tail-sell-report.md")
HOURS_BEFORE_CLOSE = 8
PRICE_BANDS = [(1, 10), (11, 20), (21, 30), (31, 50)]
FAVORITE_BAND = (81, 95)


def close_ts_of(m: dict) -> int | None:
    s = m.get("close_time")
    if not s:
        return None
    try:
        return int(datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp())
    except ValueError:
        return None


def collect(series: str) -> list[dict]:
    signals = []
    sdir = HISTORY / series
    if not sdir.is_dir():
        return signals
    for f in sorted(sdir.glob("*.json")):
        try:
            rec = json.loads(f.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        for m in rec.get("markets", []):
            if m.get("result") not in ("yes", "no"):
                continue
            ct = close_ts_of(m)
            if not ct:
                continue
            cd = snapshot_candle(m.get("candles", []), ct - HOURS_BEFORE_CLOSE * 3600)
            if cd is None:
                continue
            bid = cents(cd.get("yes_bid"), "close_dollars")
            ask = cents(cd.get("yes_ask"), "close_dollars")
            if ask is None or not (1 <= ask <= 99):
                continue
            later_high = [
                cents(c.get("price"), "high_dollars")
                for c in m.get("candles", [])
                if (c.get("end_period_ts") or 0) > (cd.get("end_period_ts") or 0)
            ]
            signals.append({
                "series": series,
                "ticker": m.get("ticker"),
                "interior": is_interior(m),
                "bid_c": bid,
                "ask_c": ask,
                "settled_yes": m.get("result") == "yes",
                "maker_filled": any(h is not None and h >= ask for h in later_high),
                "maker_filled_cons": any(h is not None and h > ask for h in later_high),
            })
    return signals


def favorite_buy_line(rows: list[dict]) -> str:
    """Taker-buy the 81-95c favorites at the ask (AAA-gas inversion check)."""
    lo, hi = FAVORITE_BAND
    fav = [r for r in rows if lo <= r["ask_c"] <= hi]
    if not fav:
        return f"- favorites {lo}-{hi}¢ (taker buy): no signals"
    n = len(fav)
    wins = sum(1 for r in fav if r["settled_yes"])
    # Buy at ask a: win -> (100-a), lose -> -a; taker fee on the buy.
    from tail_sell_backtest import taker_fee_c
    evs = [(100 - r["ask_c"] if r["settled_yes"] else -r["ask_c"]) - taker_fee_c(r["ask_c"])
           for r in fav]
    return (f"- favorites {lo}-{hi}¢ (taker buy): **{n}**  ·  win {100 * wins // n}%  "
            f"·  avg ask {sum(r['ask_c'] for r in fav) / n:.0f}¢  "
            f"·  net EV **{sum(evs) / n:+.1f}¢**  ·  tot {sum(evs) / 100:+.2f}")


def main() -> int:
    header = (
        "| Cohort | n | Implied | Settled YES | Overpriced pts | "
        "Taker sell EV¢ | Taker tot$ | Maker fill | OPTI EV¢/sig | OPTI tot$ | "
        "CONS EV¢/sig | CONS tot$ |\n"
        "|--------|---|---------|------------|----------------|"
        "---------------|-----------|------------|--------------|-----------|"
        "--------------|-----------|"
    )
    all_signals = []
    lines = [
        "# Structural Tail-Sell — calibration-scan leader series",
        "",
        f"Generated {datetime.now().isoformat(timespec='seconds')}  ·  "
        f"snapshot {HOURS_BEFORE_CLOSE}h before close  ·  "
        "same trade/fee model as tail-sell-report.md",
        "",
    ]
    for series in SERIES:
        rows = collect(series)
        all_signals += rows
        if not rows:
            lines += [f"## {series} — no cached data", ""]
            continue
        lines += [f"## {series}  (signals {len(rows)})", "", header]
        for lo, hi in PRICE_BANDS:
            band = [r for r in rows if lo <= r["ask_c"] <= hi]
            lines.append(fmt_row(f"ask {lo}-{hi}¢", band_stats(band)))
        lines += ["", favorite_buy_line(rows), ""]

    lines += ["## POOLED (all structural series)", "", header]
    for lo, hi in PRICE_BANDS:
        band = [r for r in all_signals if lo <= r["ask_c"] <= hi]
        lines.append(fmt_row(f"ask {lo}-{hi}¢", band_stats(band)))
    lines += ["", favorite_buy_line(all_signals), ""]

    REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"signals total: {len(all_signals)}")
    print(f"[ok] report -> {REPORT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
