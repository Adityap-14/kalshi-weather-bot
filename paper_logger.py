"""Daily paper-only logger for the confluence gate. NEVER trades.

Records what the confluence strategy *would* have entered each day and the
settle result, appending to a persistent ledger so the out-of-sample sample (N)
grows one day at a time on clean data. This is the $0 forward test that must
show edge before any real money is considered.

It reuses the EXACT engine from confluence_backtest.py (same signals, same
bucket logic, same configs) so paper == backtest == future live. No divergence.

Usage:
    python paper_logger.py            # process all fully-covered days (idempotent)
    python paper_logger.py 2026-05-29 # process one specific day

Outputs (in C:\\Reports\\PurpleSalmon):
    confluence-paper-log.jsonl        # append-only-ish ledger, deduped by date+city+policy
    confluence-paper-scoreboard.md    # running cumulative scoreboard
"""

from __future__ import annotations

import json
import sys
from datetime import date, datetime

import confluence_backtest as cb

LEDGER = cb.REPORTS_DIR / "confluence-paper-log.jsonl"
SCOREBOARD = cb.REPORTS_DIR / "confluence-paper-scoreboard.md"

TODAY = date.today()


def _key(rec: dict) -> tuple[str, str, str]:
    return (rec["date"], rec["city"], rec["policy"])


def load_ledger() -> dict[tuple, dict]:
    out: dict[tuple, dict] = {}
    if not LEDGER.exists():
        return out
    with LEDGER.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            out[_key(rec)] = rec
    return out


def save_ledger(ledger: dict[tuple, dict]) -> None:
    rows = sorted(ledger.values(), key=lambda r: (r["date"], r["city"], r["policy"]))
    with LEDGER.open("w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r) + "\n")


def day_is_complete(day) -> bool:
    """A day is settled once it is in the past (high is final, full history logged)."""
    try:
        d = datetime.strptime(day.name, "%Y-%m-%d").date()
    except ValueError:
        return False
    return d < TODAY


def process_day(day, ledger: dict[tuple, dict]) -> int:
    cov = cb.coverage(day)
    if not all(cov.values()):
        return 0
    try:
        pdf = json.loads((day / "pdf-extraction-cache.json").read_text(encoding="utf-8"))
        prices = json.loads((day / "kalshi-prices.json").read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return 0

    positions = (pdf.get("extraction") or {}).get("analyzed_positions") or []
    approved = [p for p in positions if p.get("pdf_status") == "APPROVED"]
    if not approved:
        return 0

    city_buckets = cb.load_city_buckets(prices)
    frows_by_city = cb.load_forecast_rows(day / "forecast-history.jsonl")
    ptimes, psnaps = cb.load_price_timeline(day / "kalshi-history.jsonl")
    actuals = cb.actual_highs_from_forecast(frows_by_city)
    settled = day_is_complete(day)

    n_written = 0
    for pos in approved:
        city = pos.get("city")
        if city not in city_buckets or city not in actuals:
            continue
        frows = frows_by_city.get(city) or []
        if not frows:
            continue
        trades = cb.simulate_city_day(
            day.name, city, pos, city_buckets[city], frows,
            ptimes, psnaps, actuals[city], cb.CONFLUENCE_CONFIGS,
        )
        for t in trades:
            rec = dict(t.__dict__)
            rec["settled"] = settled
            rec["logged_at"] = datetime.now().isoformat(timespec="seconds")
            k = _key(rec)
            prev = ledger.get(k)
            # don't overwrite a settled record with a pending one
            if prev and prev.get("settled") and not settled:
                continue
            ledger[k] = rec
            n_written += 1
    return n_written


def _agg(recs: list[dict]) -> dict:
    placed = [r for r in recs if r.get("net_c") is not None and r.get("settled")]
    n = len(placed)
    if n == 0:
        return {"n": 0, "win_pct": 0.0, "net": 0.0, "net_total": 0.0}
    wins = sum(1 for r in placed if r.get("won"))
    return {
        "n": n,
        "win_pct": 100.0 * wins / n,
        "net": sum(r["net_c"] for r in placed) / n,
        "net_total": sum(r["net_c"] for r in placed) / 100.0,
    }


def write_scoreboard(ledger: dict[tuple, dict]) -> None:
    recs = list(ledger.values())
    policies = ["maxwell_primary_early", "maxwell_box_fav_early", "maxwell_fragile",
                "top_box_early", "top_box_cheap_rel10", "top_box_noon_cap70",
                "mkt_fav_noon", "mkt_fav_final_LA"]
    policies += [c["label"] for c in cb.CONFLUENCE_CONFIGS]
    dates = sorted({r["date"] for r in recs})
    settled_dates = sorted({r["date"] for r in recs if r.get("settled")})
    pending = sorted({r["date"] for r in recs if not r.get("settled")})

    lines = ["# Confluence Paper Scoreboard", ""]
    lines.append(f"Generated: {datetime.now().isoformat(timespec='seconds')}")
    lines.append("")
    lines.append("**$0 forward paper test. No money, no orders.** Same engine as "
                 "confluence_backtest.py. A policy earns trust only when its Net EV "
                 "is clearly positive over a meaningful, growing N of SETTLED days.")
    lines.append("")
    lines.append(f"- Settled days logged: {len(settled_dates)}"
                 + (f" ({settled_dates[0]} … {settled_dates[-1]})" if settled_dates else ""))
    if pending:
        lines.append(f"- Pending (not yet settled): {', '.join(pending)}")
    lines.append("")
    lines.append("## Cumulative (settled only)")
    lines.append("")
    lines.append("| Policy | Trades | Win% | Net EV ¢/contract | Net total $ |")
    lines.append("|--------|--------|------|-------------------|-------------|")
    for pol in policies:
        a = _agg([r for r in recs if r["policy"] == pol])
        lines.append(f"| {pol} | {a['n']} | {a['win_pct']:.0f}% | "
                     f"{a['net']:+.1f} | {a['net_total']:+.2f} |")
    lines.append("")

    SCOREBOARD.write_text("\n".join(lines), encoding="utf-8")

    print(f"Ledger: {len(recs)} records across {len(dates)} days "
          f"({len(settled_dates)} settled).")
    print(f"{'policy':<24}{'N':>5}{'win%':>7}{'netEV':>8}{'net$':>9}")
    for pol in policies:
        a = _agg([r for r in recs if r["policy"] == pol])
        print(f"{pol:<24}{a['n']:>5}{a['win_pct']:>6.0f}%{a['net']:>+8.1f}{a['net_total']:>+9.2f}")
    print(f"\nWrote {SCOREBOARD}\nWrote {LEDGER}")


def main(argv: list[str]) -> None:
    ledger = load_ledger()
    target = argv[1] if len(argv) > 1 else None
    days = cb.discover_days()
    if target:
        days = [d for d in days if d.name == target]
        if not days:
            print(f"No report folder for {target}")
            return

    total_new = 0
    for day in days:
        total_new += process_day(day, ledger)
    save_ledger(ledger)
    print(f"Processed {len(days)} day(s); wrote/updated {total_new} records.\n")
    write_scoreboard(ledger)


if __name__ == "__main__":
    main(sys.argv)
