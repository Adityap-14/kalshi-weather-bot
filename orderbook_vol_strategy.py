"""Exploratory microstructure strategy: orderbook + intraday volatility. READ-ONLY.

Derives signals purely from kalshi-history.jsonl tick data (NOT Maxwell's box):
  R_fav   : at a decision time, buy the city's favorite (highest-ask) between-bucket.
  R_conv  : buy the favorite ONLY if its spread is tight and recent volatility is low
            (conviction/convergence) AND it is still < 80c (room to run).
  R_mom   : buy the bucket whose ask rose the most over the prior ~2h (momentum).
Settle vs ground-truth high (max peak_so_far). Net of entry fee. Benchmark to beat
is top_box_early (~+2.3c/ct on current 9-day sample, and fragile).

No trading, no Kalshi calls.
"""

from __future__ import annotations

import json
import statistics as st
from bisect import bisect_left, bisect_right
from datetime import datetime

import confluence_backtest as cb

DECISION_HOUR = 11  # wall-clock hour to make the call


def ticker_series(path) -> dict[str, list[tuple[datetime, int, int]]]:
    out: dict[str, list[tuple[datetime, int, int]]] = {}
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            tkr, ts = r.get("ticker"), cb._parse_ts(r.get("ts"))
            bid, ask = r.get("yes_bid_cents"), r.get("yes_ask_cents")
            if not tkr or ts is None or bid is None or ask is None:
                continue
            out.setdefault(tkr, []).append((ts, bid, ask))
    for t in out:
        out[t].sort(key=lambda x: x[0])
    return out


def at_time(series: list[tuple[datetime, int, int]], t: datetime):
    """Last (bid, ask) at or before t."""
    i = bisect_right([x[0] for x in series], t) - 1
    return (series[i][1], series[i][2]) if i >= 0 else (None, None)


def recent_vol(series, t: datetime, window_min: int = 90) -> float | None:
    lo = t.timestamp() - window_min * 60
    asks = [a for (ts, b, a) in series if lo <= ts.timestamp() <= t.timestamp()]
    return st.pstdev(asks) if len(asks) >= 3 else None


def momentum(series, t: datetime, lookback_min: int = 120) -> float | None:
    past = datetime.fromtimestamp(t.timestamp() - lookback_min * 60)
    b0, a0 = at_time(series, past)
    b1, a1 = at_time(series, t)
    if a0 is None or a1 is None:
        return None
    return a1 - a0


def run() -> None:
    days = [d for d in cb.discover_days() if all(cb.coverage(d).values())]
    res = {k: [] for k in ("R_fav", "R_conv", "R_mom")}

    for day in days:
        try:
            prices = json.loads((day / "kalshi-prices.json").read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        buckets = cb.load_city_buckets(prices)
        frows = cb.load_forecast_rows(day / "forecast-history.jsonl")
        actuals = cb.actual_highs_from_forecast(frows)
        series = ticker_series(day / "kalshi-history.jsonl")
        day_str = day.name
        T = cb._parse_ts(f"{day_str}T{DECISION_HOUR:02d}:00:00")

        for city, bks in buckets.items():
            if city not in actuals or not bks:
                continue
            hi = cb._round_high(actuals[city])
            # snapshot each bucket at T
            snap = []
            for b in bks:
                s = series.get(b.ticker)
                if not s:
                    continue
                bid, ask = at_time(s, T)
                if ask is None or ask <= 0 or ask >= 100:
                    continue
                snap.append((b, bid, ask, recent_vol(s, T), momentum(s, T)))
            if not snap:
                continue

            def settle(b, ask):
                won = b.contains(hi)
                return (100 if won else 0) - ask - cb._fee_cents(ask), won

            # R_fav: highest ask
            b, bid, ask, vol, mom = max(snap, key=lambda x: x[2])
            net, won = settle(b, ask)
            res["R_fav"].append((net, won))

            # R_conv: favorite with tight spread + low vol + room to run
            spread = (ask - bid) if bid is not None else 99
            if spread <= 3 and (vol is not None and vol <= 4) and ask < 80:
                net, won = settle(b, ask)
                res["R_conv"].append((net, won))

            # R_mom: biggest positive ask momentum, enter if 40<=ask<85
            cand = [x for x in snap if x[4] is not None and 40 <= x[2] < 85]
            if cand:
                b, bid, ask, vol, mom = max(cand, key=lambda x: x[4])
                if mom > 0:
                    net, won = settle(b, ask)
                    res["R_mom"].append((net, won))

    lines = ["# Orderbook + Volatility Strategy (exploratory)", "",
             f"Decision time: {DECISION_HOUR}:00 wall-clock. Settle vs max-peak-so-far truth. "
             f"Benchmark: top_box_early ~+2.3c/ct (fragile).", "",
             "| Rule | N | Win% | EV c/ct | Net $ |",
             "|------|---|------|---------|-------|"]
    for k in ("R_fav", "R_conv", "R_mom"):
        v = res[k]
        n = len(v)
        if not n:
            lines.append(f"| {k} | 0 | - | - | - |")
            continue
        wins = sum(1 for _, w in v if w)
        net = sum(x for x, _ in v)
        lines.append(f"| {k} | {n} | {100*wins/n:.0f}% | {net/n:+.1f} | {net/100:+.2f} |")
    lines += ["", "R_fav=buy favorite. R_conv=favorite w/ tight spread+low vol+ask<80. "
              "R_mom=biggest morning ask-momentum bucket (40-85c)."]
    out = cb.REPORTS_DIR / "orderbook-vol-report.md"
    out.write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))
    print(f"\nWrote {out}")


if __name__ == "__main__":
    run()
