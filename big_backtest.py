"""Big-sample, price-only backtest on the 300-day Kalshi history cache. READ-ONLY.

Maxwell-free reformulation of the surviving candidate: at a morning decision time,
find the MARKET'S OWN implied favorite bucket (highest yes_ask), then test buying
the bucket one/two steps HIGHER (the "upper tail"), conditioned on price. Scored
against real Kalshi settlement results (the YES bucket). Benchmarks: buy favorite,
buy the upper bucket unconditionally.

Data: C:\\Reports\\PurpleSalmon\\kalshi_history\\{series}\\{event}.json
Entry = yes_ask close at the chosen hour-before-close. Settle = $1 if that bucket
is the YES bucket else $0. Fee = ceil(7*P*(1-P))c on entry. Hold to settle.
"""

from __future__ import annotations

import glob
import json
import math
import statistics as st
from collections import defaultdict

CACHE = r"C:\Reports\PurpleSalmon\kalshi_history\*\*.json"
OUT = r"C:\Reports\PurpleSalmon\big-backtest-report.md"
DECISION_HOURS = [16, 12, 8]   # hours before market close
PRIMARY_H = 12


def fee_cents(p: float) -> int:
    P = p / 100.0
    return math.ceil(7.0 * P * (1.0 - P))


def _cents(d: dict | None, side: str) -> int | None:
    """yes_ask/yes_bid close in cents from a candle's nested dollars string."""
    if not d:
        return None
    v = (d.get(side) or {}).get("close_dollars")
    if v is None:
        return None
    try:
        return round(float(v) * 100)
    except (TypeError, ValueError):
        return None


def ask_bid_at(candles: list[dict], target_ts: int) -> tuple[int | None, int | None]:
    """Last candle at or before target_ts -> (ask_c, bid_c)."""
    chosen = None
    for c in candles:
        ts = c.get("end_period_ts")
        if ts is None:
            continue
        if ts <= target_ts:
            chosen = c
        else:
            break
    if chosen is None:
        return None, None
    return _cents(chosen, "yes_ask"), _cents(chosen, "yes_bid")


def month_of(event: str) -> str:
    # e.g. KXHIGHAUS-26APR01 -> APR
    tail = event.split("-")[-1]
    for m in ("JAN", "FEB", "MAR", "APR", "MAY", "JUN",
              "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"):
        if m in tail:
            return m
    return "?"


def close_ts(markets: list[dict]) -> int | None:
    import datetime as dt
    for m in markets:
        s = m.get("close_time")
        if s:
            try:
                return int(dt.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp())
            except ValueError:
                pass
    return None


def load_events() -> list[dict]:
    out = []
    for f in glob.glob(CACHE):
        try:
            out.append(json.load(open(f, encoding="utf-8")))
        except (json.JSONDecodeError, OSError):
            continue
    return out


def betweens(ev: dict) -> list[dict]:
    bs = [m for m in ev["markets"] if m.get("strike_type") == "between"
          and m.get("floor_strike") is not None]
    bs.sort(key=lambda m: m["floor_strike"])
    return bs


def yes_between_ticker(ev: dict) -> str | None:
    for m in ev["markets"]:
        if m.get("strike_type") == "between" and m.get("result") == "yes":
            return m.get("ticker")
    return None


def settle(ask: int | None, is_yes: bool) -> float | None:
    if ask is None or ask <= 0 or ask >= 100:
        return None
    return (100 if is_yes else 0) - ask - fee_cents(ask)


def run() -> None:
    events = load_events()
    # records[(policy, H)] = list of dict(net, win, ask, month)
    rec: dict[tuple, list[dict]] = defaultdict(list)

    for ev in events:
        bs = betweens(ev)
        if len(bs) < 3:
            continue
        ct = close_ts(ev["markets"])
        if ct is None:
            continue
        yes_tk = yes_between_ticker(ev)   # may be None if edge settled
        mo = month_of(ev["event"])

        for H in DECISION_HOURS:
            target = ct - H * 3600
            asks = []
            for b in bs:
                a, _bid = ask_bid_at(b.get("candles") or [], target)
                asks.append(a)
            valid = [(i, a) for i, a in enumerate(asks) if a is not None and 0 < a < 100]
            if len(valid) < 2:
                continue
            fav_i = max(valid, key=lambda x: x[1])[0]

            def emit(policy: str, idx: int):
                if idx < 0 or idx >= len(bs):
                    return
                a = asks[idx]
                is_yes = (bs[idx].get("ticker") == yes_tk)
                net = settle(a, is_yes)
                if net is None:
                    return
                rec[(policy, H)].append({"net": net, "win": is_yes, "ask": a, "month": mo})

            emit("favorite", fav_i)
            emit("one_above", fav_i + 1)
            emit("two_above", fav_i + 2)
            emit("one_below", fav_i - 1)

    _report(rec, len(events))


def agg(rows: list[dict]) -> tuple[int, float, float, float]:
    n = len(rows)
    if not n:
        return 0, 0.0, 0.0, 0.0
    wins = sum(1 for r in rows if r["win"])
    net = sum(r["net"] for r in rows)
    return n, 100 * wins / n, net / n, net / 100


def _report(rec: dict, n_events: int) -> None:
    L = ["# Big-Sample Price-Only Backtest", ""]
    L.append(f"Events: {n_events} city-days. Entry = yes_ask at H hours before close, "
             "settle vs real Kalshi result, net of entry fee. 'favorite' = highest-ask "
             "bucket; 'one_above'/'two_above' = buckets above it (upper tail); "
             "'one_below' = bucket below.")
    L.append("")
    L.append("## By policy x decision time")
    L.append("| Policy | H(hrs pre-close) | N | Win% | EV ¢/ct | Net $ |")
    L.append("|--------|------------------|---|------|---------|-------|")
    for pol in ("favorite", "one_below", "one_above", "two_above"):
        for H in DECISION_HOURS:
            n, w, ev, tot = agg(rec.get((pol, H), []))
            L.append(f"| {pol} | {H} | {n} | {w:.0f}% | {ev:+.1f} | {tot:+.2f} |")
    L.append("")

    rows = rec.get(("one_above", PRIMARY_H), [])
    L.append(f"## 'one_above' by entry-price band (H={PRIMARY_H})")
    L.append("Underpriced if Win% >> avg ask.")
    L.append("| Ask band | N | Win% | Avg ask | EV ¢/ct |")
    L.append("|----------|---|------|---------|---------|")
    for lo, hi in [(1, 15), (16, 30), (31, 45), (46, 60), (61, 80), (81, 99)]:
        sub = [r for r in rows if lo <= r["ask"] <= hi]
        n, w, ev, _ = agg(sub)
        avg = st.mean(r["ask"] for r in sub) if sub else 0
        L.append(f"| {lo}-{hi} | {n} | {w:.0f}% | {avg:.0f} | {ev:+.1f} |")
    L.append("")

    L.append(f"## 'one_above' entry-price cap sweep (H={PRIMARY_H})")
    L.append("| Cap (ask<=) | N | Win% | EV ¢/ct | Net $ |")
    L.append("|-------------|---|------|---------|-------|")
    for cap in (20, 30, 40, 50, 60, 99):
        sub = [r for r in rows if r["ask"] <= cap]
        n, w, ev, tot = agg(sub)
        L.append(f"| {cap} | {n} | {w:.0f}% | {ev:+.1f} | {tot:+.2f} |")
    L.append("")

    L.append(f"## Regime slice: 'one_above' ask<=45 by month (H={PRIMARY_H})")
    L.append("| Month | N | Win% | EV ¢/ct | Net $ |")
    L.append("|-------|---|------|---------|-------|")
    sub_all = [r for r in rows if r["ask"] <= 45]
    by_mo = defaultdict(list)
    for r in sub_all:
        by_mo[r["month"]].append(r)
    for mo in sorted(by_mo):
        n, w, ev, tot = agg(by_mo[mo])
        L.append(f"| {mo} | {n} | {w:.0f}% | {ev:+.1f} | {tot:+.2f} |")
    L.append("")

    open(OUT, "w", encoding="utf-8").write("\n".join(L))
    print("\n".join(L))
    print(f"\nWrote {OUT}")


if __name__ == "__main__":
    run()
