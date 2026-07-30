"""
tail_sell_backtest.py

Tests the OTHER side of the early market: selling the cheap buckets.

Whelan et al. (300k+ Kalshi contracts) + lycheedata's full settled history both
say low-priced contracts win LESS often than their price implies (favorite-
longshot bias). Our own top_box_early test showed BUYING early is ~0 EV. This
backtest asks: what was the EV of SELLING YES on cheap buckets at the morning
snapshot (14:00 UTC, before US peak heat), across the cached 20-city / 63-day
hourly-candle history?

Two execution modes per signal:
  - TAKER: sell YES at the standing bid, full taker fee.
  - MAKER (opti): rest an offer at the standing ask; counted filled if a later
    candle ever trades at/above it. Quarter taker fee. Optimistic fill — same
    convention as maker-mode-report.

Reads:  C:\\Reports\\PurpleSalmon\\kalshi_history\\{series}\\{event}.json
Writes: C:\\Reports\\PurpleSalmon\\tail-sell-report.md
Read-only w.r.t. trading. $0.
"""

from __future__ import annotations

import json
import math
import statistics
from datetime import datetime, timezone
from pathlib import Path

HISTORY = Path(r"C:\Reports\PurpleSalmon\kalshi_history")
REPORT = Path(r"C:\Reports\PurpleSalmon\tail-sell-report.md")

SNAPSHOT_HOUR_UTC = 14          # ~7 AM PT / 10 AM ET — before US peak heat
TAKER_FEE_RATE = 0.07           # fee = rate * P * (1-P), per contract
MAKER_FEE_FRACTION = 0.25       # maker pays ~1/4 of taker fee
PRICE_BANDS = [(1, 10), (11, 20), (21, 30), (31, 50)]
MIN_PREMIUM_C = 1               # selling at a 0c bid is not a trade

_MONTHS = {m: i + 1 for i, m in enumerate(
    ["JAN", "FEB", "MAR", "APR", "MAY", "JUN",
     "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"])}


def event_date_utc(event: str) -> datetime | None:
    """KXHIGHAUS-26APR01 -> datetime(2026, 4, 1, SNAPSHOT_HOUR_UTC, tz=UTC)."""
    code = event.rsplit("-", 1)[-1]
    if len(code) != 7:
        return None
    try:
        yy, mon, dd = int(code[:2]), _MONTHS[code[2:5]], int(code[5:7])
    except (KeyError, ValueError):
        return None
    return datetime(2000 + yy, mon, dd, SNAPSHOT_HOUR_UTC, tzinfo=timezone.utc)


def cents(c: dict | None, field: str) -> int | None:
    """Candle sub-dict dollars-string -> integer cents."""
    if not c:
        return None
    v = c.get(field)
    if v is None:
        return None
    try:
        return round(float(v) * 100)
    except (TypeError, ValueError):
        return None


def taker_fee_c(price_c: int) -> float:
    p = price_c / 100.0
    return math.ceil(TAKER_FEE_RATE * p * (1 - p) * 100)


def snapshot_candle(candles: list[dict], target_ts: int) -> dict | None:
    """Last candle ending at/before the snapshot time."""
    best = None
    for c in candles:
        ts = c.get("end_period_ts")
        if ts is not None and ts <= target_ts:
            best = c
    return best


def is_interior(m: dict) -> bool:
    return m.get("floor_strike") is not None and m.get("cap_strike") is not None


def collect_signals() -> list[dict]:
    signals = []
    for sdir in sorted(HISTORY.iterdir()):
        if not sdir.is_dir():
            continue
        for f in sorted(sdir.glob("*.json")):
            try:
                rec = json.loads(f.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                continue
            snap_dt = event_date_utc(rec.get("event", ""))
            if snap_dt is None:
                continue
            target_ts = int(snap_dt.timestamp())
            for m in rec.get("markets", []):
                if m.get("result") not in ("yes", "no"):
                    continue
                cd = snapshot_candle(m.get("candles", []), target_ts)
                if cd is None:
                    continue
                bid = cents(cd.get("yes_bid"), "close_dollars")
                ask = cents(cd.get("yes_ask"), "close_dollars")
                if ask is None or not (1 <= ask <= 99):
                    continue
                # Fill check for the maker offer: any later candle trading
                # at/above our resting ask.
                later_high = [
                    cents(c.get("price"), "high_dollars")
                    for c in m.get("candles", [])
                    if (c.get("end_period_ts") or 0) > (cd.get("end_period_ts") or 0)
                ]
                maker_filled = any(h is not None and h >= ask for h in later_high)
                # CONS: a later trade printed STRICTLY ABOVE our offer — a buyer
                # paid more than our price, so ours must have been lifted first.
                maker_filled_cons = any(h is not None and h > ask for h in later_high)
                signals.append({
                    "series": rec.get("series"),
                    "event": rec.get("event"),
                    "ticker": m.get("ticker"),
                    "interior": is_interior(m),
                    "bid_c": bid,
                    "ask_c": ask,
                    "settled_yes": m.get("result") == "yes",
                    "maker_filled": maker_filled,
                    "maker_filled_cons": maker_filled_cons,
                })
    return signals


def sell_ev_c(premium_c: int, settled_yes: bool, fee_c: float) -> float:
    return premium_c - fee_c - (100 if settled_yes else 0)


def band_stats(rows: list[dict]) -> dict | None:
    n = len(rows)
    if n == 0:
        return None
    yes_rate = sum(1 for r in rows if r["settled_yes"]) / n
    implied = statistics.mean(r["ask_c"] for r in rows) / 100.0

    taker = [r for r in rows if r["bid_c"] is not None and r["bid_c"] >= MIN_PREMIUM_C]
    taker_evs = [sell_ev_c(r["bid_c"], r["settled_yes"], taker_fee_c(r["bid_c"]))
                 for r in taker]
    maker = [r for r in rows if r["maker_filled"]]
    maker_evs = [sell_ev_c(r["ask_c"], r["settled_yes"],
                           taker_fee_c(r["ask_c"]) * MAKER_FEE_FRACTION)
                 for r in maker]
    # Per-SIGNAL maker EV: unfilled offers score 0 (same as maker-mode-report).
    maker_per_signal = sum(maker_evs) / n if n else 0.0
    cons = [r for r in rows if r["maker_filled_cons"]]
    cons_evs = [sell_ev_c(r["ask_c"], r["settled_yes"],
                          taker_fee_c(r["ask_c"]) * MAKER_FEE_FRACTION)
                for r in cons]
    cons_per_signal = sum(cons_evs) / n if n else 0.0

    def mean_sd(evs: list[float]) -> tuple[float, float]:
        if not evs:
            return 0.0, 0.0
        mu = statistics.mean(evs)
        sd = statistics.stdev(evs) if len(evs) > 1 else 0.0
        return mu, sd

    t_mu, t_sd = mean_sd(taker_evs)
    t_t = (t_mu / (t_sd / math.sqrt(len(taker_evs)))) if t_sd and len(taker_evs) > 1 else 0.0
    return {
        "n": n,
        "implied_pct": implied * 100,
        "yes_pct": yes_rate * 100,
        "overprice_pts": implied * 100 - yes_rate * 100,
        "taker_n": len(taker_evs),
        "taker_ev": t_mu,
        "taker_t": t_t,
        "taker_tot": sum(taker_evs) / 100,
        "maker_fill_pct": 100 * len(maker) / n,
        "maker_ev_per_signal": maker_per_signal,
        "maker_tot": sum(maker_evs) / 100,
        "cons_fill_pct": 100 * len(cons) / n,
        "cons_ev_per_signal": cons_per_signal,
        "cons_tot": sum(cons_evs) / 100,
    }


def fmt_row(label: str, s: dict | None) -> str:
    if s is None:
        return f"| {label} | 0 | - | - | - | - | - | - | - | - | - | - |"
    return (f"| {label} | {s['n']} | {s['implied_pct']:.1f}% | {s['yes_pct']:.1f}% | "
            f"{s['overprice_pts']:+.1f} | {s['taker_ev']:+.1f} (t {s['taker_t']:.1f}) | "
            f"{s['taker_tot']:+.2f} | {s['maker_fill_pct']:.0f}% | "
            f"{s['maker_ev_per_signal']:+.1f} | {s['maker_tot']:+.2f} | "
            f"{s['cons_ev_per_signal']:+.1f} | {s['cons_tot']:+.2f} |")


def main() -> int:
    signals = collect_signals()
    print(f"signals at {SNAPSHOT_HOUR_UTC}:00 UTC snapshot: {len(signals)}")

    header = (
        "| Cohort | n | Implied | Settled YES | Overpriced pts | "
        "Taker sell EV¢ | Taker tot$ | Maker fill | OPTI EV¢/sig | OPTI tot$ | "
        "CONS EV¢/sig | CONS tot$ |\n"
        "|--------|---|---------|------------|----------------|"
        "---------------|-----------|------------|--------------|-----------|"
        "--------------|-----------|"
    )
    lines = [
        "# Tail-Sell Backtest — selling cheap early buckets (favorite-longshot harvest)",
        "",
        f"Generated {datetime.now().isoformat(timespec='seconds')}  ·  "
        f"snapshot {SNAPSHOT_HOUR_UTC}:00 UTC  ·  signals {len(signals)}  ·  "
        f"source: kalshi_history cache (20 series, hourly candles)",
        "",
        "**Question:** cheap morning buckets are overpriced per Whelan/lycheedata — "
        "was systematically SELLING them at the morning snapshot +EV after fees? "
        "Selling YES at premium p risks (100−p) per contract. Maker = rest offer at "
        "ask, opti fill (later trade printed at/above it), ¼ fee. Per-signal maker EV "
        "counts unfilled as 0.",
        "",
    ]
    for shape_label, shape_rows in [
        ("ALL buckets", signals),
        ("interior buckets only", [s for s in signals if s["interior"]]),
        ("edge/tail buckets only", [s for s in signals if not s["interior"]]),
    ]:
        lines += [f"## {shape_label}", "", header]
        for lo, hi in PRICE_BANDS:
            band = [s for s in shape_rows if lo <= s["ask_c"] <= hi]
            lines.append(fmt_row(f"ask {lo}-{hi}¢", band_stats(band)))
        lines.append("")

    REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"[ok] report -> {REPORT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
