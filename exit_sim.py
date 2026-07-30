"""Exit-rule simulator for the top_box_early edge candidate. READ-ONLY.

Question: do stop-losses or take-profits improve the hold-to-settle edge we found
in top_box_early (buy the top bucket of Maxwell's box at the morning ask)?

We replay each entry's INTRADAY bid path (from kalshi-history.jsonl) and apply
exit policies, selling at the yes_bid when triggered, else holding to settle.
Fees: ceil(7*P*(1-P))c on entry buy AND on any exit sell; settlement has no fee.

Reuses the confluence_backtest engine for entries/buckets so nothing diverges.
"""

from __future__ import annotations

import json
from bisect import bisect_left
from datetime import datetime

import confluence_backtest as cb


def load_ticker_series(path) -> dict[str, list[tuple[datetime, int, int]]]:
    """ticker -> sorted [(ts, yes_bid, yes_ask)]."""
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
            tkr = r.get("ticker")
            ts = cb._parse_ts(r.get("ts"))
            bid = r.get("yes_bid_cents")
            ask = r.get("yes_ask_cents")
            if not tkr or ts is None or bid is None or ask is None:
                continue
            out.setdefault(tkr, []).append((ts, bid, ask))
    for tkr in out:
        out[tkr].sort(key=lambda x: x[0])
    return out


# Exit policies: each maps an entry (price, won, bid-path-after-entry) -> exit proceeds (cents).
def apply_policy(name: str, entry: int, won: bool,
                 path: list[tuple[datetime, int, int]]) -> tuple[float, bool]:
    """Return (net_cents, exited_early). Sell at yes_bid on trigger; else settle."""
    settle = 100 if won else 0
    entry_fee = cb._fee_cents(entry)

    def held() -> tuple[float, bool]:
        return settle - entry - entry_fee, False

    def sell_at(bid: int) -> tuple[float, bool]:
        return bid - entry - entry_fee - cb._fee_cents(bid), True

    if name == "hold":
        return held()

    tp = {"tp80": 80, "tp85": 85, "tp90": 90, "tp85_stop10": 85, "tp90_stop15": 90}.get(name)
    stop = {"stop10": 10, "stop15": 15, "tp85_stop10": 10, "tp90_stop15": 15}.get(name)

    for ts, bid, ask in path:
        if tp is not None and bid >= tp:
            return sell_at(bid)
        if stop is not None and bid <= stop:
            return sell_at(bid)
    return held()


POLICIES = ["hold", "tp80", "tp85", "tp90", "stop10", "stop15",
            "tp85_stop10", "tp90_stop15"]


def run() -> None:
    days = [d for d in cb.discover_days() if all(cb.coverage(d).values())]
    results: dict[str, list[float]] = {p: [] for p in POLICIES}
    wins: dict[str, int] = {p: 0 for p in POLICIES}
    n_entries = 0

    for day in days:
        try:
            pdf = json.loads((day / "pdf-extraction-cache.json").read_text(encoding="utf-8"))
            prices = json.loads((day / "kalshi-prices.json").read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        pos = [p for p in (pdf.get("extraction") or {}).get("analyzed_positions") or []
               if p.get("pdf_status") == "APPROVED"]
        if not pos:
            continue
        buckets = cb.load_city_buckets(prices)
        frows = cb.load_forecast_rows(day / "forecast-history.jsonl")
        actuals = cb.actual_highs_from_forecast(frows)
        ptimes, psnaps = cb.load_price_timeline(day / "kalshi-history.jsonl")
        series = load_ticker_series(day / "kalshi-history.jsonl")

        for p in pos:
            city = p.get("city")
            if city not in buckets or city not in actuals or not frows.get(city):
                continue
            bf, bc = cb.maxwell_box(p)
            topb = cb.top_box_bucket(buckets[city], bf, bc)
            if topb is None:
                continue
            entry_ts = cb._parse_ts(frows[city][0].get("ts"))
            entry_ask = cb.asks_at_or_before(ptimes, psnaps, entry_ts).get(topb.ticker) if entry_ts else None
            if entry_ask is None or entry_ask <= 0 or entry_ask >= 100:
                continue
            won = topb.contains(cb._round_high(actuals[city]))
            # bid path strictly after entry
            full = series.get(topb.ticker, [])
            idx = bisect_left([x[0] for x in full], entry_ts) if entry_ts else 0
            path = full[idx:]
            n_entries += 1
            for pol in POLICIES:
                net, _ = apply_policy(pol, entry_ask, won, path)
                results[pol].append(net)
                if net > 0:
                    wins[pol] += 1

    print(f"top_box_early entries replayed: {n_entries} (over {len(days)} days)\n")
    print(f"{'exit policy':<14}{'N':>4}{'profitable%':>12}{'netEV c/ct':>12}{'net$':>9}")
    for pol in POLICIES:
        vals = results[pol]
        n = len(vals)
        if not n:
            continue
        ev = sum(vals) / n
        print(f"{pol:<14}{n:>4}{100*wins[pol]/n:>11.0f}%{ev:>+12.1f}{sum(vals)/100:>+9.2f}")
    print("\nnetEV is per-contract after entry+exit fees. 'hold' = settle, no early exit.")
    print("tpNN = take-profit: sell when yes_bid >= NN. stopNN = sell when yes_bid <= NN.")


if __name__ == "__main__":
    run()
