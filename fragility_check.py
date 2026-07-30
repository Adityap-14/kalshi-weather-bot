"""Read-only fragility / concentration audit of the `top_box_early` edge.

Stress-tests the `top_box_early` candidate from confluence_backtest.py:
for each APPROVED Maxwell pick, buy the TOP bucket of Maxwell's box at the
morning ask (the ask at/just before the FIRST forecast-history ts for that
city), hold to settle, net = settle - entry_ask - fee.

This script NEVER trades and NEVER calls Kalshi. It only reads local report
folders and reuses confluence_backtest helpers. It writes one markdown report
and prints REAL numbers.

Analyses:
  1. Per-DAY breakdown (net$, EV/contract, N).
  2. Per-CITY breakdown (win%, EV/contract, N).
  3. Leave-one-out: drop best DAY / best CITY, does edge survive?
  4. Concentration: top-1 / top-2 day share, top-1 city share of net$.
  5. Ground-truth risk: late capture window + western/late-peaking city.
  6. Verdict.
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, r"C:\Users\prabh\Downloads\Hackerthon\kalshi-bot")
import confluence_backtest as cb  # noqa: E402

REPORTS_DIR = Path(r"C:\Reports\PurpleSalmon")
OUT_MD = REPORTS_DIR / "fragility-report.md"

# Western / late-peaking cities whose daily high may land after a capture
# window that ended before 16:00 local-ish wall clock in the feed.
LATE_PEAK_CITIES = frozenset(
    {"Phoenix", "Las Vegas", "Los Angeles", "LA",
     "San Francisco", "Seattle", "Denver"}
)
LATE_CAPTURE_HOUR_CUTOFF = 16


@dataclass(frozen=True)
class Entry:
    """One settled top_box_early contract."""

    date: str
    city: str
    entry_ask: int
    settle: int
    net_c: float
    won: bool
    last_fc_hour: int
    late_peak_city: bool


def _last_forecast_hour(frows: list[dict]) -> int:
    """Hour of the last forecast-history ts for a city (-1 if unknown)."""
    for row in reversed(frows):
        ts = cb._parse_ts(row.get("ts"))
        if ts is not None:
            return ts.hour
    return -1


def collect_entries() -> list[Entry]:
    """Replay top_box_early across the 8 usable days; return settled entries."""
    entries: list[Entry] = []
    for day in cb.discover_days():
        if not all(cb.coverage(day).values()):
            continue
        try:
            pdf = json.loads(
                (day / "pdf-extraction-cache.json").read_text(encoding="utf-8")
            )
            prices = json.loads(
                (day / "kalshi-prices.json").read_text(encoding="utf-8")
            )
        except (json.JSONDecodeError, OSError):
            continue

        positions = (pdf.get("extraction") or {}).get("analyzed_positions") or []
        approved = [p for p in positions if p.get("pdf_status") == "APPROVED"]
        if not approved:
            continue

        city_buckets = cb.load_city_buckets(prices)
        frows_by_city = cb.load_forecast_rows(day / "forecast-history.jsonl")
        ptimes, psnaps = cb.load_price_timeline(day / "kalshi-history.jsonl")
        actuals = cb.actual_highs_from_forecast(frows_by_city)

        for pos in approved:
            city = pos.get("city")
            if city not in city_buckets or city not in actuals:
                continue
            frows = frows_by_city.get(city) or []
            if not frows:
                continue
            entry = _build_entry(
                day.name, city, pos, city_buckets[city], frows,
                ptimes, psnaps, actuals[city],
            )
            if entry is not None:
                entries.append(entry)
    return entries


def _build_entry(date: str, city: str, pos: dict, buckets: list,
                 frows: list[dict], ptimes: list, psnaps: list,
                 actual_high: float) -> Entry | None:
    """Construct a settled Entry for top_box_early, or None if not tradeable."""
    bf, bc = cb.maxwell_box(pos)
    topb = cb.top_box_bucket(buckets, bf, bc)
    if topb is None:
        return None

    first_ts = cb._parse_ts(frows[0].get("ts"))
    if first_ts is None:
        return None
    first_asks = cb.asks_at_or_before(ptimes, psnaps, first_ts)
    entry_ask = first_asks.get(topb.ticker)
    if entry_ask is None or entry_ask <= 0 or entry_ask >= 100:
        return None

    won = topb.contains(cb._round_high(actual_high))
    settle = 100 if won else 0
    net = settle - entry_ask - cb._fee_cents(entry_ask)

    last_hour = _last_forecast_hour(frows)
    return Entry(
        date=date,
        city=city,
        entry_ask=int(entry_ask),
        settle=settle,
        net_c=float(net),
        won=bool(won),
        last_fc_hour=last_hour,
        late_peak_city=city in LATE_PEAK_CITIES,
    )


def _agg(entries: list[Entry]) -> dict:
    """Aggregate net$/EV/win% over a list of entries."""
    n = len(entries)
    if n == 0:
        return {"n": 0, "wins": 0, "win_pct": 0.0, "ev_c": 0.0, "net_d": 0.0}
    wins = sum(1 for e in entries if e.won)
    net_total_c = sum(e.net_c for e in entries)
    return {
        "n": n,
        "wins": wins,
        "win_pct": 100.0 * wins / n,
        "ev_c": net_total_c / n,
        "net_d": net_total_c / 100.0,
    }


def _group_by(entries: list[Entry], key: str) -> dict[str, list[Entry]]:
    out: dict[str, list[Entry]] = {}
    for e in entries:
        out.setdefault(getattr(e, key), []).append(e)
    return out


def build_report(entries: list[Entry]) -> str:
    """Render the fragility markdown report from settled entries."""
    overall = _agg(entries)
    by_day = _group_by(entries, "date")
    by_city = _group_by(entries, "city")

    day_aggs = {d: _agg(es) for d, es in sorted(by_day.items())}
    city_aggs = {c: _agg(es) for c, es in sorted(by_city.items())}

    lines: list[str] = []
    lines.append("# top_box_early Fragility / Concentration Audit")
    lines.append("")
    lines.append("**Read-only.** No orders placed, no Kalshi calls. Reuses "
                 "`confluence_backtest.py`. Entry = morning yes_ask (at/just "
                 "before the first forecast-history ts per city); settle = $1 "
                 "if realized station high in the top box bucket else $0; fee = "
                 "ceil(7·P·(1−P))¢; hold to settle, 1 contract/pick.")
    lines.append("")
    lines.append(f"Overall: N={overall['n']}, "
                 f"win {overall['win_pct']:.0f}% "
                 f"({overall['wins']}/{overall['n']}), "
                 f"EV {overall['ev_c']:+.1f}¢/contract, "
                 f"net {overall['net_d']:+.2f}$.")
    lines.append("")

    # ---- 1. Per-day ----
    lines.append("## 1. Per-day breakdown")
    lines.append("")
    lines.append("| Day | N | Win% | EV ¢/contract | Net $ |")
    lines.append("|-----|---|------|---------------|-------|")
    for d, a in day_aggs.items():
        lines.append(f"| {d} | {a['n']} | {a['win_pct']:.0f}% | "
                     f"{a['ev_c']:+.1f} | {a['net_d']:+.2f} |")
    lines.append("")
    pos_days = [d for d, a in day_aggs.items() if a["net_d"] > 0]
    neg_days = [d for d, a in day_aggs.items() if a["net_d"] < 0]
    lines.append(f"- Net-positive days: {len(pos_days)} "
                 f"({', '.join(pos_days) or 'none'})")
    lines.append(f"- Net-negative days: {len(neg_days)} "
                 f"({', '.join(neg_days) or 'none'})")
    lines.append("")

    # ---- 2. Per-city ----
    lines.append("## 2. Per-city breakdown")
    lines.append("")
    lines.append("| City | N | Win% | EV ¢/contract | Net $ |")
    lines.append("|------|---|------|---------------|-------|")
    for c, a in sorted(city_aggs.items(), key=lambda kv: kv[1]["net_d"],
                       reverse=True):
        lines.append(f"| {c} | {a['n']} | {a['win_pct']:.0f}% | "
                     f"{a['ev_c']:+.1f} | {a['net_d']:+.2f} |")
    lines.append("")

    # ---- 3. Leave-one-out ----
    lines.append("## 3. Leave-one-out")
    lines.append("")
    best_day = max(day_aggs, key=lambda d: day_aggs[d]["net_d"])
    best_city = max(city_aggs, key=lambda c: city_aggs[c]["net_d"])
    loo_day = _agg([e for e in entries if e.date != best_day])
    loo_city = _agg([e for e in entries if e.city != best_city])
    lines.append(f"- Best single day: **{best_day}** "
                 f"(net {day_aggs[best_day]['net_d']:+.2f}$, "
                 f"EV {day_aggs[best_day]['ev_c']:+.1f}¢).")
    lines.append(f"  - Drop it -> N={loo_day['n']}, "
                 f"EV {loo_day['ev_c']:+.1f}¢, net {loo_day['net_d']:+.2f}$ "
                 f"-> edge {'SURVIVES' if loo_day['net_d'] > 0 else 'COLLAPSES'}.")
    lines.append(f"- Best single city: **{best_city}** "
                 f"(net {city_aggs[best_city]['net_d']:+.2f}$, "
                 f"EV {city_aggs[best_city]['ev_c']:+.1f}¢).")
    lines.append(f"  - Drop it -> N={loo_city['n']}, "
                 f"EV {loo_city['ev_c']:+.1f}¢, net {loo_city['net_d']:+.2f}$ "
                 f"-> edge {'SURVIVES' if loo_city['net_d'] > 0 else 'COLLAPSES'}.")
    lines.append("")

    # ---- 4. Concentration ----
    lines.append("## 4. Concentration of net$")
    lines.append("")
    total_net = overall["net_d"]
    day_nets = sorted((a["net_d"] for a in day_aggs.values()), reverse=True)
    city_nets = sorted((a["net_d"] for a in city_aggs.values()), reverse=True)
    top1_day = day_nets[0] if day_nets else 0.0
    top2_day = sum(day_nets[:2])
    top1_city = city_nets[0] if city_nets else 0.0

    def _pct(part: float) -> str:
        if total_net == 0:
            return "n/a (total net = 0)"
        return f"{100.0 * part / total_net:.0f}%"

    lines.append(f"- Total net: {total_net:+.2f}$.")
    lines.append(f"- Top-1 day net: {top1_day:+.2f}$ = {_pct(top1_day)} "
                 f"of total.")
    lines.append(f"- Top-2 days net: {top2_day:+.2f}$ = {_pct(top2_day)} "
                 f"of total.")
    lines.append(f"- Top-1 city net: {top1_city:+.2f}$ = {_pct(top1_city)} "
                 f"of total.")
    lines.append("")

    # ---- 5. Ground-truth risk ----
    lines.append("## 5. Ground-truth settlement risk")
    lines.append("")
    risky = [e for e in entries
             if e.late_peak_city and e.last_fc_hour < LATE_CAPTURE_HOUR_CUTOFF]
    lines.append(f"Entries that are BOTH a western/late-peaking city AND whose "
                 f"day's last forecast-history ts hour < {LATE_CAPTURE_HOUR_CUTOFF} "
                 f"(capture may have ended before a late high): "
                 f"**{len(risky)} / {overall['n']}**.")
    lines.append("")
    if risky:
        lines.append("| Day | City | Last FC hour | Won | Net ¢ |")
        lines.append("|-----|------|--------------|-----|-------|")
        for e in sorted(risky, key=lambda x: (x.date, x.city)):
            lines.append(f"| {e.date} | {e.city} | {e.last_fc_hour} | "
                         f"{'Y' if e.won else 'N'} | {e.net_c:+.0f} |")
        lines.append("")
        risky_net = sum(e.net_c for e in risky) / 100.0
        lines.append(f"Net$ riding on these uncertain-settlement entries: "
                     f"{risky_net:+.2f}$ "
                     f"({_pct(risky_net)} of total net).")
        lines.append("")

    return "\n".join(lines)


def main() -> None:
    entries = collect_entries()
    report = build_report(entries)
    OUT_MD.write_text(report, encoding="utf-8")

    overall = _agg(entries)
    print(f"Settled top_box_early entries: N={overall['n']}, "
          f"win {overall['win_pct']:.0f}%, EV {overall['ev_c']:+.1f}c, "
          f"net {overall['net_d']:+.2f}$")
    print("")
    print("Per-day net$:")
    for d, es in sorted(_group_by(entries, "date").items()):
        a = _agg(es)
        print(f"  {d}: N={a['n']:>2} win {a['win_pct']:>3.0f}% "
              f"EV {a['ev_c']:>+6.1f}c net {a['net_d']:>+6.2f}$")
    print("")
    print(f"Wrote {OUT_MD}")


if __name__ == "__main__":
    main()
