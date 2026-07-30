"""Faithful Maxwell-playbook backtest. READ-ONLY.

Tests what Maxwell ACTUALLY tells you to do, which we never tested before:
  - buy his PRIMARY leg (not our own bucket choice),
  - enter ONLY when the live station temperature crosses his entry_trigger
    (a filter that skips cold-start days where the forecast is wrong),
  - exit per playbook (modelled as take-profit when the leg rallies) vs hold.

Compared against the blind morning entry we had been doing. 8 days w/ both his
PDF playbook and intraday temp+price data. No trading, no Kalshi calls.
"""

from __future__ import annotations

import json
import re

import confluence_backtest as cb
from exit_sim import apply_policy, load_ticker_series


def trigger_temp(pos: dict) -> float | None:
    m = re.search(r"(\d+(?:\.\d+)?)", pos.get("entry_trigger") or "")
    return float(m.group(1)) if m else None


def live_temp(row: dict) -> float | None:
    vals = [row.get("current_temp_f"), row.get("peak_so_far_f")]
    vals = [v for v in vals if v is not None]
    return max(vals) if vals else None


def run() -> None:
    days = [d for d in cb.discover_days() if all(cb.coverage(d).values())]
    res = {k: [] for k in ("blind_hold", "trigger_hold", "trigger_tp85")}
    n_picks = n_fired = n_nofire = 0
    nofire_would_win = 0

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
            leg = cb.maxwell_primary_bucket(p, buckets[city])
            if leg is None:
                continue
            thr = trigger_temp(p)
            rows = frows[city]
            won = leg.contains(cb._round_high(actuals[city]))
            n_picks += 1

            # blind morning entry (what we had been doing)
            t0 = cb._parse_ts(rows[0].get("ts"))
            ask0 = cb.asks_at_or_before(ptimes, psnaps, t0).get(leg.ticker) if t0 else None
            if ask0 is not None and 0 < ask0 < 100:
                net = (100 if won else 0) - ask0 - cb._fee_cents(ask0)
                res["blind_hold"].append((net, won))

            # find trigger fire time
            t_trig = None
            for r in rows:
                tmp = live_temp(r)
                if thr is not None and tmp is not None and tmp >= thr:
                    t_trig = cb._parse_ts(r.get("ts"))
                    break

            if t_trig is None:
                n_nofire += 1
                if won:
                    nofire_would_win += 1
                continue
            n_fired += 1

            entry = cb.asks_at_or_before(ptimes, psnaps, t_trig).get(leg.ticker)
            if entry is None or entry <= 0 or entry >= 100:
                continue
            # bid path after trigger entry, for take-profit exits
            full = series.get(leg.ticker, [])
            idx = next((i for i, x in enumerate(full) if x[0] >= t_trig), len(full))
            path = full[idx:]
            for pol, key in (("hold", "trigger_hold"), ("tp85", "trigger_tp85")):
                net, _ = apply_policy(pol, entry, won, path)
                res[key].append((net, won))

    print(f"approved picks: {n_picks} | trigger fired: {n_fired} | "
          f"never fired (skipped): {n_nofire} (of those, {nofire_would_win} "
          f"would have WON if entered blind)\n")
    print(f"{'policy':<16}{'N':>4}{'win%':>7}{'EV c/ct':>9}{'net$':>9}")
    for k in ("blind_hold", "trigger_hold", "trigger_tp85"):
        v = res[k]
        n = len(v)
        if not n:
            print(f"{k:<16}{0:>4}")
            continue
        wins = sum(1 for _, w in v if w)
        net = sum(x for x, _ in v)
        print(f"{k:<16}{n:>4}{100*wins/n:>6.0f}%{net/n:>+9.1f}{net/100:>+9.2f}")
    print("\nblind_hold = his primary leg, bought at morning open, held (what we did).")
    print("trigger_hold = his primary leg, entered only when station temp >= his trigger.")
    print("trigger_tp85 = same, but take-profit (sell at bid) when it rallies to 85c.")


if __name__ == "__main__":
    run()
