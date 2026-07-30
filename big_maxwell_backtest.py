"""Big-sample faithful-Maxwell backtest: his picks vs real Kalshi prices+settlement.

Combines:
  - Maxwell's parsed picks (pdf-extraction-cache.json) across 39 days, incl. his
    PRIMARY LEG and his INTENDED entry price (momentum_primary_price_c),
  - real Kalshi candlestick prices (kalshi_history cache, 5 cities),
  - real Kalshi settlement results (the YES bucket).

Tests two entry assumptions to isolate whether his edge is the PICK or the PRICE:
  his_price   = enter at the price his report states (what HE claims to fill).
  market_ask  = enter at the actual market ask ~12h before close (what a FOLLOWER
                reacting to his call would really pay).

Read-only. No trading, no Kalshi calls (uses the local candle cache).
"""

from __future__ import annotations

import glob
import json
import math
import os
from collections import defaultdict
from datetime import datetime

import big_backtest as bb

CACHE = r"C:\Reports\PurpleSalmon\kalshi_history"
REPORTS = r"C:\Reports\PurpleSalmon"
OUT = os.path.join(REPORTS, "maxwell-faithful-big-report.md")

CITY_SERIES = {
    "Atlanta": "KXHIGHTATL", "Austin": "KXHIGHAUS", "Boston": "KXHIGHTBOS",
    "Chicago": "KXHIGHCHI", "DC": "KXHIGHTDC", "Dallas": "KXHIGHTDAL",
    "Denver": "KXHIGHDEN", "Houston": "KXHIGHTHOU", "LA": "KXHIGHLAX",
    "Las Vegas": "KXHIGHTLV", "Miami": "KXHIGHMIA", "Minneapolis": "KXHIGHTMIN",
    "NYC": "KXHIGHNY", "New Orleans": "KXHIGHTNOLA", "OKC": "KXHIGHTOKC",
    "Philadelphia": "KXHIGHPHIL", "Phoenix": "KXHIGHTPHX",
    "San Antonio": "KXHIGHTSATX", "San Francisco": "KXHIGHTSFO",
    "Seattle": "KXHIGHTSEA",
}
DECISION_H = 12


def datecode(folder: str) -> str | None:
    try:
        return datetime.strptime(folder, "%Y-%m-%d").strftime("%y%b%d").upper()
    except ValueError:
        return None


def load_event(series: str, code: str) -> dict | None:
    p = os.path.join(CACHE, series, f"{series}-{code}.json")
    if not os.path.exists(p):
        return None
    try:
        return json.load(open(p, encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def match_leg(markets: list[dict], floor_f, cap_f) -> dict | None:
    btw = [m for m in markets if m.get("strike_type") == "between"
           and m.get("floor_strike") is not None]
    for m in btw:
        if m.get("floor_strike") == floor_f and m.get("cap_strike") == cap_f:
            return m
    if floor_f is not None and cap_f is not None:
        mid = (floor_f + cap_f) / 2
        for m in btw:
            if m["floor_strike"] <= mid <= m["cap_strike"]:
                return m
    return None


def main() -> None:
    rows = []
    folders = sorted(glob.glob(os.path.join(REPORTS, "2026-*")))
    for folder in folders:
        name = os.path.basename(folder)
        code = datecode(name)
        if not code:
            continue
        ext_p = os.path.join(folder, "pdf-extraction-cache.json")
        if not os.path.exists(ext_p):
            continue
        try:
            ext = json.load(open(ext_p, encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        pos = [p for p in (ext.get("extraction") or {}).get("analyzed_positions") or []
               if p.get("pdf_status") == "APPROVED"]
        for p in pos:
            city = p.get("city")
            series = CITY_SERIES.get(city)
            if not series:
                continue
            ev = load_event(series, code)
            if not ev:
                continue
            leg = match_leg(ev["markets"], p.get("momentum_primary_leg_floor_f"),
                            p.get("momentum_primary_leg_ceiling_f"))
            if not leg:
                continue
            is_yes = (leg.get("result") == "yes")
            his_price = p.get("momentum_primary_price_c")
            ct = bb.close_ts(ev["markets"])
            mkt_ask = None
            if ct:
                mkt_ask, _bid = bb.ask_bid_at(leg.get("candles") or [], ct - DECISION_H * 3600)
            rows.append({
                "date": name, "month": code[2:5], "city": city,
                "is_yes": is_yes, "his_price": his_price, "mkt_ask": mkt_ask,
            })
    report(rows)


def settle_net(price, is_yes: bool):
    if price is None or price <= 0 or price >= 100:
        return None
    return (100 if is_yes else 0) - price - bb.fee_cents(price)


def agg(rows, price_key):
    nets, wins, n = [], 0, 0
    for r in rows:
        net = settle_net(r[price_key], r["is_yes"])
        if net is None:
            continue
        nets.append(net)
        n += 1
        if r["is_yes"]:
            wins += 1
    if not n:
        return (0, 0.0, 0.0, 0.0)
    return (n, 100 * wins / n, sum(nets) / n, sum(nets) / 100)


def report(rows):
    L = ["# Faithful Maxwell — Big Sample (his picks vs real prices/settlement)", ""]
    L.append(f"Matched picks (5 cities w/ candle data): {len(rows)} over "
             f"{len(set(r['date'] for r in rows))} days.")
    L.append("Win% = how often his primary leg actually settled YES. "
             "his_price = his stated entry; mkt_ask = real ask ~12h pre-close.")
    L.append("")
    L.append("| Entry assumption | N | Win% | EV ¢/ct | Net $ |")
    L.append("|------------------|---|------|---------|-------|")
    for label, key in (("his stated price", "his_price"), ("market ask (follower)", "mkt_ask")):
        n, w, ev, tot = agg(rows, key)
        L.append(f"| {label} | {n} | {w:.0f}% | {ev:+.1f} | {tot:+.2f} |")
    L.append("")
    # price gap
    gaps = [r["mkt_ask"] - r["his_price"] for r in rows
            if r["mkt_ask"] is not None and r["his_price"] is not None]
    if gaps:
        import statistics as st
        L.append(f"Avg (market ask − his stated price): {st.mean(gaps):+.1f}¢ "
                 f"(positive = followers pay more than he claims). "
                 f"median {st.median(gaps):+.0f}¢, n={len(gaps)}.")
        L.append("")
    L.append("## By month (market-ask entry — what you'd really get)")
    L.append("| Month | N | Win% | EV ¢/ct | Net $ |")
    L.append("|-------|---|------|---------|-------|")
    by = defaultdict(list)
    for r in rows:
        by[r["month"]].append(r)
    for m in sorted(by):
        n, w, ev, tot = agg(by[m], "mkt_ask")
        L.append(f"| {m} | {n} | {w:.0f}% | {ev:+.1f} | {tot:+.2f} |")
    L.append("")
    L.append("## By city (market-ask entry)")
    L.append("| City | N | Win% | EV ¢/ct | Net $ |")
    L.append("|------|---|------|---------|-------|")
    byc = defaultdict(list)
    for r in rows:
        byc[r["city"]].append(r)
    for c in sorted(byc):
        n, w, ev, tot = agg(byc[c], "mkt_ask")
        L.append(f"| {c} | {n} | {w:.0f}% | {ev:+.1f} | {tot:+.2f} |")
    open(OUT, "w", encoding="utf-8").write("\n".join(L))
    print("\n".join(L))
    print(f"\nWrote {OUT}")


if __name__ == "__main__":
    main()
