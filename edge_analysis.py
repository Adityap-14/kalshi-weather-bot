"""Fragility + mispricing analysis of the top_box_early edge candidate. READ-ONLY.

Reconstructs the 25 top_box_early entries and asks two questions:
  A. FRAGILITY  - is the +$2.18 / +8.7c edge broad, or concentrated in a few
                  days/cities (i.e. noise)?
  B. MISPRICING - is the edge a buy-below-fair-value effect, and what entry-price
                  discipline is optimal?

Reuses confluence_backtest engine so nothing diverges. No trading, no Kalshi calls.
"""

from __future__ import annotations

import json
import statistics as st
from collections import defaultdict
from datetime import date, datetime

import confluence_backtest as cb

TODAY = date.today()


def collect_entries() -> list[dict]:
    """Reconstruct every top_box_early entry across COMPLETE covered days.

    Excludes any day that is not strictly in the past: an in-progress day's
    'actual high' (max peak_so_far so far) is incomplete and would fake losses.
    """
    out: list[dict] = []
    for day in cb.discover_days():
        if not all(cb.coverage(day).values()):
            continue
        try:
            if datetime.strptime(day.name, "%Y-%m-%d").date() >= TODAY:
                continue
        except ValueError:
            continue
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

        for p in pos:
            city = p.get("city")
            if city not in buckets or city not in actuals or not frows.get(city):
                continue
            bf, bc = cb.maxwell_box(p)
            topb = cb.top_box_bucket(buckets[city], bf, bc)
            if topb is None:
                continue
            entry_ts = cb._parse_ts(frows[city][0].get("ts"))
            morning = cb.asks_at_or_before(ptimes, psnaps, entry_ts) if entry_ts else {}
            ask = morning.get(topb.ticker)
            if ask is None or ask <= 0 or ask >= 100:
                continue
            favb = cb.box_favorite(buckets[city], bf, bc, morning)
            fav_ask = morning.get(favb.ticker) if favb else None
            won = topb.contains(cb._round_high(actuals[city]))
            settle = 100 if won else 0
            net = settle - ask - cb._fee_cents(ask)
            last_ts = cb._parse_ts(frows[city][-1].get("ts"))
            out.append({
                "date": day.name, "city": city,
                "bucket": f"{int(topb.floor)}-{int(topb.cap)}",
                "entry_ask": ask, "fav_ask": fav_ask,
                "is_top_the_fav": (favb is not None and favb.ticker == topb.ticker),
                "won": won, "net": net,
                "last_capture_hour": last_ts.hour if last_ts else None,
            })
    return out


def _ev(rows: list[dict]) -> tuple[int, float, float, float]:
    n = len(rows)
    if not n:
        return 0, 0.0, 0.0, 0.0
    wins = sum(1 for r in rows if r["won"])
    net = sum(r["net"] for r in rows)
    return n, 100 * wins / n, net / n, net / 100


WESTERN = {"Phoenix", "Las Vegas", "LA", "San Francisco", "Seattle", "Denver"}


def fragility(entries: list[dict]) -> list[str]:
    L = ["## A. Fragility / concentration", ""]
    n, win, ev, tot = _ev(entries)
    L.append(f"Baseline top_box_early: N={n}, win {win:.0f}%, EV {ev:+.1f}c/contract, net ${tot:+.2f}")
    L.append("")

    by_day = defaultdict(list)
    for r in entries:
        by_day[r["date"]].append(r)
    L.append("### Per day")
    L.append("| Date | N | Win% | EV c/ct | Net $ |")
    L.append("|------|---|------|---------|-------|")
    day_net = {}
    for d in sorted(by_day):
        dn, dw, de, dt = _ev(by_day[d])
        day_net[d] = dt
        L.append(f"| {d} | {dn} | {dw:.0f}% | {de:+.1f} | {dt:+.2f} |")
    L.append("")

    by_city = defaultdict(list)
    for r in entries:
        by_city[r["city"]].append(r)
    L.append("### Per city")
    L.append("| City | N | Win% | EV c/ct | Net $ |")
    L.append("|------|---|------|---------|-------|")
    city_net = {}
    for c in sorted(by_city, key=lambda c: -_ev(by_city[c])[3]):
        cn, cw, ce, ct = _ev(by_city[c])
        city_net[c] = ct
        L.append(f"| {c} | {cn} | {cw:.0f}% | {ce:+.1f} | {ct:+.2f} |")
    L.append("")

    # leave-one-out
    best_day = max(day_net, key=lambda d: day_net[d])
    best_city = max(city_net, key=lambda c: city_net[c])
    no_day = [r for r in entries if r["date"] != best_day]
    no_city = [r for r in entries if r["city"] != best_city]
    nd = _ev(no_day); ncy = _ev(no_city)
    L.append("### Robustness")
    L.append(f"- Best day = {best_day} (net ${day_net[best_day]:+.2f}). "
             f"Drop it -> N={nd[0]}, EV {nd[2]:+.1f}c, net ${nd[3]:+.2f}")
    L.append(f"- Best city = {best_city} (net ${city_net[best_city]:+.2f}). "
             f"Drop it -> N={ncy[0]}, EV {ncy[2]:+.1f}c, net ${ncy[3]:+.2f}")
    pos_days = sorted([v for v in day_net.values()], reverse=True)
    share1 = pos_days[0] / tot if tot else 0
    share2 = (pos_days[0] + pos_days[1]) / tot if tot and len(pos_days) > 1 else 0
    L.append(f"- Top-1 day = {share1*100:.0f}% of total net; top-2 days = {share2*100:.0f}%.")
    west = [r for r in entries if r["city"] in WESTERN and (r["last_capture_hour"] or 0) < 16]
    L.append(f"- Entries with uncertain settlement (western city + capture ended before 16:00): "
             f"{len(west)} of {n} -> their ground-truth high may be understated.")
    L.append("")
    return L


def mispricing(entries: list[dict]) -> list[str]:
    L = ["## B. Mispricing / entry-price discipline", ""]

    cheaper = [r for r in entries if r["fav_ask"] is not None]
    if cheaper:
        gaps = [r["fav_ask"] - r["entry_ask"] for r in cheaper]
        is_fav = sum(1 for r in cheaper if r["is_top_the_fav"])
        L.append(f"Top bucket vs morning box-favorite: top is the favorite in "
                 f"{is_fav}/{len(cheaper)} cases. Mean (fav_ask - top_ask) = "
                 f"{st.mean(gaps):+.1f}c (positive = top bucket is cheaper than favorite).")
        L.append("")

    L.append("### Win% by entry-price band (mispricing test)")
    L.append("If win% >> entry price, the bucket is underpriced in that band.")
    L.append("| Ask band | N | Win% | Avg ask | EV c/ct |")
    L.append("|----------|---|------|---------|---------|")
    bands = [(1, 20), (21, 40), (41, 60), (61, 80), (81, 99)]
    for lo, hi in bands:
        rows = [r for r in entries if lo <= r["entry_ask"] <= hi]
        if not rows:
            L.append(f"| {lo}-{hi} | 0 | - | - | - |")
            continue
        n, win, ev, _ = _ev(rows)
        avg = st.mean(r["entry_ask"] for r in rows)
        L.append(f"| {lo}-{hi} | {n} | {win:.0f}% | {avg:.0f} | {ev:+.1f} |")
    L.append("")

    L.append("### Entry-price cap sweep")
    L.append("| Cap (ask <=) | N | Win% | EV c/ct | Net $ |")
    L.append("|--------------|---|------|---------|-------|")
    for cap in (25, 30, 40, 50, 60, 70, 99):
        rows = [r for r in entries if r["entry_ask"] <= cap]
        n, win, ev, tot = _ev(rows)
        L.append(f"| {cap} | {n} | {win:.0f}% | {ev:+.1f} | {tot:+.2f} |")
    L.append("")

    L.append("### Relative-cheapness rule (top bucket vs morning favorite)")
    L.append("| Rule | N | Win% | EV c/ct | Net $ |")
    L.append("|------|---|------|---------|-------|")
    for margin in (0, 10, 20):
        rows = [r for r in entries if r["fav_ask"] is not None
                and r["entry_ask"] <= r["fav_ask"] - margin]
        n, win, ev, tot = _ev(rows)
        L.append(f"| top_ask <= fav_ask - {margin} | {n} | {win:.0f}% | {ev:+.1f} | {tot:+.2f} |")
    L.append("")
    return L


def main() -> None:
    entries = collect_entries()
    lines = ["# top_box_early — Fragility & Mispricing Analysis", ""]
    lines += fragility(entries)
    lines += mispricing(entries)
    out = cb.REPORTS_DIR / "edge-analysis.md"
    out.write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))
    print(f"\nWrote {out}")


if __name__ == "__main__":
    main()
