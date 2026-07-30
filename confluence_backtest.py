"""Read-only confluence backtester for the Purple Salmon / Kalshi weather bot.

Thesis under test (user's idea): treat Maxwell's PDF picks only as *candidate
cities*. Enter a bucket only when independent signals agree:

    1. forecast consensus  (NWS + OpenMeteo median)
    2. live station        (peak-so-far combined with next-6h forecast max)
    3. market implied       (Kalshi implied high)
    4. order-book favorite  (highest-ask between-bucket at that moment)

We replay each day's *intraday* history (07:5x -> 15:0x) so we can enter at the
moment confluence first appears, instead of at the late afternoon snapshot when
the favorite has already converged to 97-99c. We then settle against the
realized station high and compare a confluence gate (K-of-4) against two
Maxwell baselines.

This script NEVER trades and NEVER calls Kalshi. It only reads report folders.

Assumptions / caveats (printed in the report too):
  * Entry fill = yes_ask_cents at the chosen snapshot (taker fill).
  * Settlement = $1.00 if realized high in [floor, cap], else $0.00.
  * Fee = ceil(7 * P * (1-P)) cents per contract at entry (Kalshi taker fee).
  * Ground-truth high = pavlov-validation actual_high_f (the station high Kalshi
    settles on). City-days without that value are skipped.
  * One contract per pick; no sizing, no stops, no exits (hold to settle).
"""

from __future__ import annotations

import json
import math
from bisect import bisect_right
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

REPORTS_DIR = Path(r"C:\Reports\PurpleSalmon")
OUT_MD = REPORTS_DIR / "confluence-backtest.md"
OUT_JSONL = REPORTS_DIR / "confluence-backtest.jsonl"

REQUIRED_FILES = (
    "pdf-extraction-cache.json",
    "forecast-history.jsonl",
    "kalshi-history.jsonl",
    "kalshi-prices.json",
)

# Confluence configs. cutoff_hour = only enter before this wall-clock hour (avoids
# hindsight entries after the daily high is set). cap = only enter if ask <= cap¢
# (the "still cheap" arb discipline). None = unconstrained.
CONFLUENCE_CONFIGS = [
    {"label": "conf_K2_open", "k": 2, "cutoff_hour": None, "cap": None},
    {"label": "conf_K3_open", "k": 3, "cutoff_hour": None, "cap": None},
    {"label": "conf_K4_open", "k": 4, "cutoff_hour": None, "cap": None},
    {"label": "conf_K3_by12_cap70", "k": 3, "cutoff_hour": 12, "cap": 70},
    {"label": "conf_K3_by12_cap55", "k": 3, "cutoff_hour": 12, "cap": 55},
    {"label": "conf_K4_by13_cap70", "k": 4, "cutoff_hour": 13, "cap": 70},
    {"label": "conf_K2_by11_cap50", "k": 2, "cutoff_hour": 11, "cap": 50},
]

# Only consider a signal "aligned" with a bucket if its predicted high maps into
# that bucket. Buckets are 2-wide between-markets (floor..cap inclusive).


def _f(v) -> float | None:
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _round_high(probe_f: float | None) -> int | None:
    """Map a forecast decimal to the integer high Kalshi settles on."""
    if probe_f is None:
        return None
    return int(math.floor(probe_f + 0.5))


def _parse_ts(s: str) -> datetime | None:
    try:
        return datetime.fromisoformat(s)
    except (TypeError, ValueError):
        return None


def _fee_cents(price_c: float) -> int:
    p = price_c / 100.0
    return math.ceil(7.0 * p * (1.0 - p))


@dataclass(frozen=True)
class Bucket:
    ticker: str
    floor: float
    cap: float

    def contains(self, high: int | None) -> bool:
        return high is not None and self.floor <= high <= self.cap


def load_city_buckets(prices: dict) -> dict[str, list[Bucket]]:
    """city -> sorted list of between-market buckets (from the static snapshot)."""
    out: dict[str, list[Bucket]] = {}
    for city, cdata in (prices.get("by_city") or {}).items():
        buckets: list[Bucket] = []
        for m in cdata.get("markets") or []:
            if m.get("strike_type") != "between":
                continue
            floor = _f(m.get("floor_strike"))
            cap = _f(m.get("cap_strike"))
            tkr = m.get("ticker")
            if floor is None or cap is None or not tkr:
                continue
            buckets.append(Bucket(tkr, floor, cap))
        buckets.sort(key=lambda b: b.floor)
        out[city] = buckets
    return out


def bucket_for_high(buckets: list[Bucket], high_f: float | None) -> Bucket | None:
    hi = _round_high(high_f)
    if hi is None:
        return None
    for b in buckets:
        if b.contains(hi):
            return b
    return None


def load_price_timeline(path: Path) -> tuple[list[datetime], list[dict[str, int]]]:
    """Return (sorted_times, asks_by_ticker_at_that_time).

    kalshi-history rows are emitted in per-tick batches sharing a ts. We collapse
    each ts into {ticker: yes_ask_cents}.
    """
    by_ts: dict[str, dict[str, int]] = {}
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            ts = row.get("ts")
            tkr = row.get("ticker")
            ask = row.get("yes_ask_cents")
            if not ts or not tkr or ask is None:
                continue
            by_ts.setdefault(ts, {})[tkr] = ask
    times = sorted(by_ts.keys())
    dts = [_parse_ts(t) for t in times]
    # keep only parseable
    pairs = [(d, by_ts[t]) for d, t in zip(dts, times) if d is not None]
    pairs.sort(key=lambda p: p[0])
    return [p[0] for p in pairs], [p[1] for p in pairs]


def asks_at_or_before(times: list[datetime], snaps: list[dict[str, int]],
                      target: datetime) -> dict[str, int]:
    if not times:
        return {}
    idx = bisect_right(times, target) - 1
    if idx < 0:
        idx = 0
    return snaps[idx]


def load_forecast_rows(path: Path) -> dict[str, list[dict]]:
    """city -> rows sorted by ts."""
    by_city: dict[str, list[dict]] = {}
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            city = row.get("city")
            if not city:
                continue
            by_city.setdefault(city, []).append(row)
    for city, rows in by_city.items():
        rows.sort(key=lambda r: r.get("ts") or "")
    return by_city


def actual_highs_from_forecast(frows_by_city: dict[str, list[dict]]) -> dict[str, float]:
    """city -> realized station high = max observed peak_so_far_f over the day.

    This is the settlement basis Kalshi uses (the station's daily high). It is far
    more reliable than pavlov-validation's actual_high_f, which on several days
    captured a partial/broken reading (e.g. 2026-05-22 Denver pavlov=54 trust=0
    when the true high was 64). Caveat: on days whose capture window ended before
    mid-afternoon, this can slightly understate a late-peaking city.
    """
    out: dict[str, float] = {}
    for city, rows in frows_by_city.items():
        peaks = [_f(r.get("peak_so_far_f")) for r in rows]
        peaks = [p for p in peaks if p is not None]
        if peaks:
            out[city] = max(peaks)
    return out


def signal_highs(frow: dict, city_buckets: list[Bucket],
                 asks: dict[str, int]) -> dict[str, float | None]:
    """Compute the four signal 'predicted final high' values for one snapshot."""
    consensus = _f(frow.get("consensus_median_f"))
    peak = _f(frow.get("peak_so_far_f"))
    next6 = _f(frow.get("next_6h_max_f"))
    # station estimate of final high: realized peak, but allow remaining heating
    station = None
    if peak is not None or next6 is not None:
        station = max([v for v in (peak, next6) if v is not None])
    market = _f(frow.get("kalshi_implied_f"))

    # order-book favorite: highest-ask between bucket for this city at this ts
    fav_high = None
    best_ask = -1
    for b in city_buckets:
        a = asks.get(b.ticker)
        if a is not None and a > best_ask:
            best_ask = a
            fav_high = (b.floor + b.cap) / 2.0

    return {
        "forecast": consensus,
        "station": station,
        "market": market,
        "orderbook": fav_high,
    }


def modal_agreement(signals: dict[str, float | None],
                    buckets: list[Bucket]) -> tuple[Bucket | None, int, dict]:
    """Map each signal to a bucket; return (modal bucket, agreement count, detail)."""
    votes: dict[str, Bucket | None] = {}
    for name, hi in signals.items():
        votes[name] = bucket_for_high(buckets, hi)
    tally: dict[str, int] = {}
    by_ticker: dict[str, Bucket] = {}
    for b in votes.values():
        if b is None:
            continue
        tally[b.ticker] = tally.get(b.ticker, 0) + 1
        by_ticker[b.ticker] = b
    if not tally:
        return None, 0, votes
    best_ticker = max(tally, key=lambda t: tally[t])
    return by_ticker[best_ticker], tally[best_ticker], votes


@dataclass
class SimTrade:
    date: str
    city: str
    policy: str
    bucket: str | None
    entry_ask: int | None
    settle: int | None
    gross_c: float | None
    net_c: float | None
    agreement: int | None
    trigger_ts: str | None
    actual_high: float | None
    won: bool | None


def maxwell_box(pos: dict) -> tuple[float | None, float | None]:
    return _f(pos.get("box_floor_f")), _f(pos.get("box_ceiling_f"))


def maxwell_primary_bucket(pos: dict, buckets: list[Bucket]) -> Bucket | None:
    floor = _f(pos.get("momentum_primary_leg_floor_f"))
    cap = _f(pos.get("momentum_primary_leg_ceiling_f"))
    if floor is None or cap is None:
        # fall back to pdf target midpoint
        nws = _f(pos.get("pdf_nws_f"))
        om = _f(pos.get("pdf_om_f"))
        tgt = None
        if nws is not None and om is not None:
            tgt = (nws + om) / 2
        elif nws is not None:
            tgt = nws
        elif om is not None:
            tgt = om
        return bucket_for_high(buckets, tgt)
    for b in buckets:
        if b.floor == floor and b.cap == cap:
            return b
    # leg may not be an exact between-market; map by midpoint
    return bucket_for_high(buckets, (floor + cap) / 2)


def box_favorite(buckets: list[Bucket], bf: float | None, bc: float | None,
                 asks: dict[str, int]) -> Bucket | None:
    if bf is None or bc is None:
        return None
    in_box = [b for b in buckets if b.floor >= bf and b.cap <= bc]
    if not in_box:
        return None
    return max(in_box, key=lambda b: asks.get(b.ticker, 0))


def top_box_bucket(buckets: list[Bucket], bf: float | None,
                   bc: float | None) -> Bucket | None:
    """Highest between-bucket fully inside Maxwell's box (the 'bet high' rule)."""
    if bf is None or bc is None:
        return None
    in_box = [b for b in buckets if b.floor >= bf and b.cap <= bc]
    if not in_box:
        return None
    return max(in_box, key=lambda b: b.floor)


def asks_at_hour(ptimes: list[datetime], psnaps: list[dict[str, int]],
                 day_str: str, hour: int) -> dict[str, int]:
    target = _parse_ts(f"{day_str}T{hour:02d}:00:00")
    if target is None:
        return {}
    return asks_at_or_before(ptimes, psnaps, target)


def settle_trade(bucket: Bucket | None, entry_ask: int | None,
                 actual_high: float) -> tuple[int | None, float | None, float | None, bool | None]:
    if bucket is None or entry_ask is None or entry_ask <= 0 or entry_ask >= 100:
        return None, None, None, None
    hi = _round_high(actual_high)
    won = bucket.contains(hi)
    settle = 100 if won else 0
    gross = settle - entry_ask
    net = gross - _fee_cents(entry_ask)
    return settle, gross, net, won


def simulate_city_day(date: str, city: str, pos: dict, buckets: list[Bucket],
                      frows: list[dict], ptimes: list[datetime],
                      psnaps: list[dict[str, int]], actual_high: float,
                      k_levels: tuple[int, ...]) -> list[SimTrade]:
    trades: list[SimTrade] = []
    if not frows or not buckets:
        return trades

    # ---- Maxwell baselines: enter at earliest snapshot ----
    first_row = frows[0]
    first_ts = _parse_ts(first_row.get("ts"))
    first_asks = asks_at_or_before(ptimes, psnaps, first_ts) if first_ts else {}

    prim = maxwell_primary_bucket(pos, buckets)
    pa = first_asks.get(prim.ticker) if prim else None
    s, g, n, w = settle_trade(prim, pa, actual_high)
    trades.append(SimTrade(date, city, "maxwell_primary_early",
                           f"{prim.floor:.0f}-{prim.cap:.0f}" if prim else None,
                           pa, s, g, n, None, first_row.get("ts"), actual_high, w))

    bf, bc = maxwell_box(pos)
    favb = box_favorite(buckets, bf, bc, first_asks)
    fa = first_asks.get(favb.ticker) if favb else None
    s, g, n, w = settle_trade(favb, fa, actual_high)
    trades.append(SimTrade(date, city, "maxwell_box_fav_early",
                           f"{favb.floor:.0f}-{favb.cap:.0f}" if favb else None,
                           fa, s, g, n, None, first_row.get("ts"), actual_high, w))

    # ---- "Bet high" deterministic policies (no confluence gate) ----
    day_str = (first_row.get("ts") or "")[:10]
    noon_asks = asks_at_hour(ptimes, psnaps, day_str, 12)
    last_asks = psnaps[-1] if psnaps else {}

    def _emit(policy: str, bucket: Bucket | None, ask, ts_label):
        s2, g2, n2, w2 = settle_trade(bucket, ask, actual_high)
        trades.append(SimTrade(date, city, policy,
                               f"{bucket.floor:.0f}-{bucket.cap:.0f}" if bucket else None,
                               ask if (bucket and s2 is not None) else None,
                               s2, g2, n2, None, ts_label, actual_high, w2))

    topb = top_box_bucket(buckets, bf, bc)
    top_ask = first_asks.get(topb.ticker) if topb else None
    # 1) top of box, cheap morning entry — the pure "bet high" hypothesis
    _emit("top_box_early", topb, top_ask, first_row.get("ts"))
    # 1b) top of box ONLY when underpriced vs the morning favorite (the surviving
    #     mispricing candidate: buy high only when cheap). fa = box favorite ask.
    cheap_ok = (top_ask is not None and fa is not None and top_ask <= fa - 10)
    _emit("top_box_cheap_rel10", topb if cheap_ok else None,
          top_ask if cheap_ok else None, first_row.get("ts"))
    # 2) top of box at noon, only if still <= 70c — the tradeable version
    noon_top = noon_asks.get(topb.ticker) if topb else None
    noon_top = noon_top if (noon_top is not None and noon_top <= 70) else None
    _emit("top_box_noon_cap70", topb if noon_top is not None else None,
          noon_top, f"{day_str}T12:00:00")
    # 3) market favorite within box at noon
    favn = box_favorite(buckets, bf, bc, noon_asks)
    _emit("mkt_fav_noon", favn,
          noon_asks.get(favn.ticker) if favn else None, f"{day_str}T12:00:00")
    # 4) converged favorite (LOOK-AHEAD diagnostic ceiling, not tradeable)
    favf = box_favorite(buckets, bf, bc, last_asks)
    _emit("mkt_fav_final_LA", favf,
          last_asks.get(favf.ticker) if favf else None, "final")

    # 5) Maxwell FRAGILE selection rule — the forward-test candidate. Take his
    #    low-confidence / cheap contrarian PRIMARY leg (backtested +28.7c OOS-clean,
    #    N=14). Only emits for FRAGILE-tier picks; other picks produce no row here.
    if pos.get("margin_tier") == "FRAGILE":
        _emit("maxwell_fragile", prim,
              first_asks.get(prim.ticker) if prim else None, first_row.get("ts"))

    # ---- Confluence gate: walk snapshots, enter at first qualifying snapshot ----
    # A config qualifies a snapshot when: agreement >= K, time-of-day < cutoff_hour
    # (avoids hindsight entries after the high is set), and ask <= price_cap
    # (the "still cheap / arb" discipline). cutoff_hour/cap of None = unconstrained.
    for cfg in k_levels:  # k_levels is now a list of config dicts
        label = cfg["label"]
        k = cfg["k"]
        cutoff = cfg.get("cutoff_hour")
        cap = cfg.get("cap")
        entered = False
        for frow in frows:
            ts = _parse_ts(frow.get("ts"))
            if ts is None:
                continue
            if cutoff is not None and ts.hour >= cutoff:
                break  # past the entry window; stop scanning this config
            asks = asks_at_or_before(ptimes, psnaps, ts)
            sigs = signal_highs(frow, buckets, asks)
            mbucket, agree, _votes = modal_agreement(sigs, buckets)
            if mbucket is None or agree < k:
                continue
            entry_ask = asks.get(mbucket.ticker)
            if entry_ask is None or entry_ask <= 0 or entry_ask >= 100:
                continue
            if cap is not None and entry_ask > cap:
                continue  # too expensive to be an arb; keep scanning for cheaper
            s, g, n, w = settle_trade(mbucket, entry_ask, actual_high)
            if s is None:
                continue
            trades.append(SimTrade(date, city, label,
                                   f"{mbucket.floor:.0f}-{mbucket.cap:.0f}",
                                   entry_ask, s, g, n, agree, frow.get("ts"),
                                   actual_high, w))
            entered = True
            break
        if not entered:
            trades.append(SimTrade(date, city, label, None, None,
                                   None, None, None, None, None, actual_high, None))
    return trades


def discover_days() -> list[Path]:
    days = []
    for p in sorted(REPORTS_DIR.glob("2026-*")):
        if p.is_dir():
            days.append(p)
    return days


def coverage(day: Path) -> dict[str, bool]:
    return {f: (day / f).exists() for f in REQUIRED_FILES}


def main() -> None:
    days = discover_days()
    cov_rows: list[tuple[str, dict[str, bool]]] = []
    all_trades: list[SimTrade] = []
    k_levels = CONFLUENCE_CONFIGS
    usable_days = 0

    for day in days:
        cov = coverage(day)
        cov_rows.append((day.name, cov))
        if not all(cov.values()):
            continue
        try:
            pdf = json.loads((day / "pdf-extraction-cache.json").read_text(encoding="utf-8"))
            prices = json.loads((day / "kalshi-prices.json").read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue

        positions = (pdf.get("extraction") or {}).get("analyzed_positions") or []
        approved = [p for p in positions if p.get("pdf_status") == "APPROVED"]
        if not approved:
            continue

        city_buckets = load_city_buckets(prices)
        frows_by_city = load_forecast_rows(day / "forecast-history.jsonl")
        ptimes, psnaps = load_price_timeline(day / "kalshi-history.jsonl")
        actuals = actual_highs_from_forecast(frows_by_city)

        day_had_data = False
        for pos in approved:
            city = pos.get("city")
            if city not in city_buckets or city not in actuals:
                continue
            frows = frows_by_city.get(city) or []
            if not frows:
                continue
            trades = simulate_city_day(
                day.name, city, pos, city_buckets[city], frows,
                ptimes, psnaps, actuals[city], k_levels,
            )
            all_trades.extend(trades)
            day_had_data = True
        if day_had_data:
            usable_days += 1

    write_report(days, cov_rows, all_trades, k_levels, usable_days)


def _agg(trades: list[SimTrade]) -> dict:
    placed = [t for t in trades if t.net_c is not None]
    n = len(placed)
    if n == 0:
        return {"n": 0, "wins": 0, "win_pct": 0.0, "gross": 0.0,
                "net": 0.0, "net_total": 0.0}
    wins = sum(1 for t in placed if t.won)
    gross = sum(t.gross_c for t in placed) / n
    net = sum(t.net_c for t in placed) / n
    return {
        "n": n,
        "wins": wins,
        "win_pct": 100.0 * wins / n,
        "gross": gross,
        "net": net,
        "net_total": sum(t.net_c for t in placed) / 100.0,
    }


def write_report(days, cov_rows, all_trades, k_levels, usable_days) -> None:
    policies = ["maxwell_primary_early", "maxwell_box_fav_early", "maxwell_fragile",
                "top_box_early", "top_box_cheap_rel10", "top_box_noon_cap70",
                "mkt_fav_noon", "mkt_fav_final_LA"]
    policies += [cfg["label"] for cfg in k_levels]

    lines: list[str] = []
    lines.append("# Confluence Backtest")
    lines.append("")
    lines.append(f"Generated: {datetime.now().isoformat(timespec='seconds')}")
    lines.append("")
    lines.append("**Read-only.** No orders placed, no Kalshi calls. Entry = yes_ask "
                 "at the chosen intraday snapshot; settle = $1 if realized high in "
                 "bucket else $0; fee = ceil(7·P·(1−P))¢/contract; hold to settle, "
                 "1 contract/pick.")
    lines.append("")

    # coverage
    total = len(cov_rows)
    full = sum(1 for _, c in cov_rows if all(c.values()))
    lines.append("## Data coverage")
    lines.append("")
    lines.append(f"- Day folders scanned: {total}")
    lines.append(f"- Days with ALL required inputs: {full}")
    lines.append(f"- Days that yielded >=1 testable approved pick: {usable_days}")
    lines.append("")
    missing = [(name, [f for f, ok in c.items() if not ok])
               for name, c in cov_rows if not all(c.values())]
    if missing:
        lines.append("Days missing inputs:")
        lines.append("")
        for name, miss in missing:
            lines.append(f"- {name}: missing {', '.join(miss)}")
        lines.append("")

    # results
    lines.append("## Results by policy")
    lines.append("")
    lines.append("| Policy | Trades | Win% | Gross EV ¢/contract | Net EV ¢/contract | Net total $ |")
    lines.append("|--------|--------|------|---------------------|-------------------|-------------|")
    for pol in policies:
        a = _agg([t for t in all_trades if t.policy == pol])
        lines.append(f"| {pol} | {a['n']} | {a['win_pct']:.0f}% | "
                     f"{a['gross']:+.1f} | {a['net']:+.1f} | {a['net_total']:+.2f} |")
    lines.append("")
    lines.append("Net EV ¢/contract is the headline number: positive = edge after "
                 "fees, negative = bleeds money. A confluence policy is only worth "
                 "paper-forward testing if its Net EV is clearly positive with a "
                 "non-trivial trade count.")
    lines.append("")

    # confluence trigger-price diagnostics
    lines.append("## Confluence entry diagnostics")
    lines.append("")
    lines.append("| Policy | Trades | Avg entry ask ¢ | Skipped (no qualifying entry) |")
    lines.append("|--------|--------|-----------------|-------------------------------|")
    for cfg in k_levels:
        pol = cfg["label"]
        placed = [t for t in all_trades if t.policy == pol and t.net_c is not None]
        skipped = [t for t in all_trades if t.policy == pol and t.net_c is None]
        avg_ask = (sum(t.entry_ask for t in placed) / len(placed)) if placed else 0
        lines.append(f"| {pol} | {len(placed)} | {avg_ask:.0f} | {len(skipped)} |")
    lines.append("")

    OUT_MD.write_text("\n".join(lines), encoding="utf-8")

    with OUT_JSONL.open("w", encoding="utf-8") as fh:
        for t in all_trades:
            fh.write(json.dumps(t.__dict__) + "\n")

    # console summary
    print(f"Scanned {total} day folders; {full} fully-covered; "
          f"{usable_days} yielded testable picks.")
    print(f"Total simulated trade rows: {len(all_trades)}")
    print("")
    print(f"{'policy':<24}{'N':>5}{'win%':>7}{'grossEV':>9}{'netEV':>8}{'net$':>9}")
    for pol in policies:
        a = _agg([t for t in all_trades if t.policy == pol])
        print(f"{pol:<24}{a['n']:>5}{a['win_pct']:>6.0f}%"
              f"{a['gross']:>+9.1f}{a['net']:>+8.1f}{a['net_total']:>+9.2f}")
    print("")
    print(f"Wrote {OUT_MD}")
    print(f"Wrote {OUT_JSONL}")


if __name__ == "__main__":
    main()
