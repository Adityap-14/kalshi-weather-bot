"""Per-day post-mortem: Maxwell's picks vs trades we placed vs settlement.

Output: C:\\Reports\\PurpleSalmon\\post-mortem.md
"""
import json
from collections import defaultdict
from datetime import date
from pathlib import Path

import requests

from kalshi_auth import KalshiClient
from kalshi_live_prices import CITY_TO_SERIES, event_ticker as _evt

REPORTS = Path(r"C:\Reports\PurpleSalmon")


def load_jsonl(p: Path) -> list[dict]:
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except Exception:
            pass
    return out


def settlement_high_for(d: date, city: str) -> tuple[str | None, int | None]:
    """Find the box that settled YES for this city/date by hitting v1/events.
    Returns (box_label, high_inferred) e.g. ('87-88', 88)."""
    series = CITY_TO_SERIES.get(city)
    if not series:
        return None, None
    evt = _evt(series, d)
    try:
        r = requests.get(
            f"https://api.elections.kalshi.com/v1/events/{evt}",
            timeout=10, headers={"Accept": "application/json"},
        )
        if r.status_code != 200:
            return None, None
        data = r.json()
        markets = (data.get("event") or data).get("markets") or []
        # Box that settled YES (or trades at 99c if not formally settled)
        for m in markets:
            if m.get("strike_type") != "between":
                continue
            sv = m.get("settlement_value_centicents")
            last = m.get("last_price")
            if sv == 10000 or (sv is None and last and last >= 95):
                f = m.get("floor_strike"); c = m.get("cap_strike")
                if f is not None and c is not None:
                    return f"{int(f)}-{int(c)}", int((float(f) + float(c)) / 2)
    except Exception:
        pass
    return None, None


def per_day_report(d: date) -> str | None:
    folder = REPORTS / d.isoformat()
    if not folder.exists():
        return None
    decisions_path = folder / "decisions.json"
    trades_path = folder / "live-trades.jsonl"
    if not decisions_path.exists():
        return None

    decisions = json.loads(decisions_path.read_text(encoding="utf-8"))
    trades = load_jsonl(trades_path)

    # Index trades by ticker
    placed = []  # (city, ticker, side, fill_cents, count)
    for e in trades:
        if e.get("type") == "ORDER_PLACED":
            o = (e.get("response") or {}).get("order") or {}
            try:
                px = float(o.get("yes_price_dollars") or 0) * 100
                cnt = float(o.get("fill_count_fp") or 0)
            except Exception:
                continue
            if cnt <= 0:
                continue
            placed.append({
                "city": e.get("city"),
                "ticker": e.get("ticker"),
                "side": "buy",
                "fill_c": px,
                "count": cnt,
            })

    lines = [f"## {d.isoformat()}", ""]
    lines.append("**Maxwell picks (matrix decisions):**")
    picks = decisions.get("positions") or []
    for p in picks:
        lines.append(
            f"- {p['city']} {p.get('box_floor_f')}-{p.get('box_ceiling_f')} "
            f"· {p['action']} · score {p.get('score')}/{p.get('threshold')} "
            f"· ${p.get('size_dollars')}"
        )
    if not picks:
        lines.append("- (no positions)")

    lines.append("")
    lines.append("**Trades actually placed:**")
    if not placed:
        lines.append("- (none)")
    else:
        for t in placed:
            lines.append(
                f"- {t['city']:<14} {t['ticker'][-20:]} "
                f"BUY {int(t['count'])}c @ {int(t['fill_c'])}¢ "
                f"= ${t['count']*t['fill_c']/100:.2f}"
            )

    # Cross-reference: was each Maxwell ENTER pick actually traded?
    enter_cities = {p["city"] for p in picks if p.get("action") == "ENTER"}
    traded_cities = {t["city"] for t in placed}
    missed = enter_cities - traded_cities
    extra = traded_cities - enter_cities
    if missed:
        lines.append(f"- ⚠ ENTER picks NOT traded: {sorted(missed)}")
    if extra:
        lines.append(f"- ⚠ traded but not in ENTER picks: {sorted(extra)}")

    # Settlement check per traded ticker
    lines.append("")
    lines.append("**Outcomes:**")
    by_city_trades = defaultdict(list)
    for t in placed:
        by_city_trades[t["city"]].append(t)
    day_pl = 0.0
    for city, ts in by_city_trades.items():
        winning_box, _hi = settlement_high_for(d, city)
        # Pick's box range
        pick = next((p for p in picks if p["city"] == city), None)
        pick_box = (f"{pick.get('box_floor_f')}-{pick.get('box_ceiling_f')}"
                    if pick else "?")
        buy_total = sum(t["count"] * t["fill_c"] / 100 for t in ts)
        # Did any traded ticker match the winning box? Inspect ticker text
        hit = False
        if winning_box:
            wlo, whi = winning_box.split("-")
            for t in ts:
                # Box ticker fmt e.g. ...-B89.5 → midpoint 89.5 (so covers 89-90)
                tkr = t["ticker"]
                if "-B" in tkr:
                    try:
                        mid = float(tkr.rsplit("-B", 1)[1])
                        # YES paid if mid is in winning_box range
                        if int(mid) == int(wlo) or int(mid - 0.5) == int(wlo):
                            hit = True
                    except Exception:
                        pass
        # Better: use Kalshi position realized to compute actual P&L
        verdict = "HIT" if hit else "MISS"
        lines.append(f"- {city:<14} pick box {pick_box} · actual won {winning_box or '?'} "
                     f"· buy ${buy_total:.2f} · {verdict}")
    lines.append("")
    return "\n".join(lines)


def main() -> None:
    out_lines = ["# Daily post-mortem", "", "Generated " + __import__('datetime').datetime.now().isoformat(timespec='seconds'), ""]
    # Walk every dated folder
    days = sorted(p.name for p in REPORTS.iterdir() if p.is_dir() and p.name.count("-") == 2)
    for dn in days:
        try:
            d = date.fromisoformat(dn)
        except Exception:
            continue
        rpt = per_day_report(d)
        if rpt:
            out_lines.append(rpt)

    # Per-position Kalshi P&L summary table — built from fills + settlement
    # lookups. Kalshi auto-settles YES contracts at $1 with NO sell fill,
    # so we must look up settlement_value_centicents from v1/events to
    # credit winning positions correctly.
    out_lines.append("## Kalshi realized P&L by position (weather only, with settlements)")
    out_lines.append("")
    c = KalshiClient()
    f = c.get_fills(limit=500)
    fills = (f or {}).get("fills") or []
    by_ticker = defaultdict(lambda: {"buy_$": 0.0, "sell_$": 0.0, "buy_c": 0.0, "sell_c": 0.0, "fees": 0.0})
    for fl in fills:
        t = fl.get("ticker") or fl.get("market_ticker")
        if not t or not t.startswith("KXHIGH"):
            continue  # weather markets only
        side = fl.get("action")
        px = float(fl.get("yes_price_dollars") or 0)
        cnt = float(fl.get("count_fp") or 0)
        fee = float(fl.get("fee_cost") or 0)
        by_ticker[t][f"{side}_$"] += px * cnt
        by_ticker[t][f"{side}_c"] += cnt
        by_ticker[t]["fees"] += fee

    # Look up settlement for each unique event ticker
    event_settle: dict[str, dict[str, int]] = {}  # event → {ticker: settle_value_cc}
    for t in by_ticker:
        evt = t.rsplit("-", 1)[0]  # KXHIGHTATL-26MAY18-B89.5 → KXHIGHTATL-26MAY18
        if evt in event_settle:
            continue
        try:
            r = requests.get(f"https://api.elections.kalshi.com/v1/events/{evt}", timeout=10)
            if r.status_code == 200:
                data = r.json()
                ms = (data.get("event") or data).get("markets") or []
                event_settle[evt] = {
                    (m.get("ticker_name") or m.get("ticker") or ""): m.get("settlement_value_centicents")
                    for m in ms
                }
        except Exception:
            event_settle[evt] = {}

    rows = []
    for t, d in by_ticker.items():
        buy_c = d["buy_c"]; sell_c = d["sell_c"]
        unsold = max(buy_c - sell_c, 0)
        evt = t.rsplit("-", 1)[0]
        sv_cc = event_settle.get(evt, {}).get(t)
        # Credit unsold contracts at settlement value (in $)
        settle_credit = 0.0
        if sv_cc is not None and unsold > 0:
            settle_credit = unsold * (sv_cc / 10000.0)
        realized = d["sell_$"] + settle_credit - d["buy_$"] - d["fees"]
        try:
            datepart = t.split("-")[1]
            yy = "20" + datepart[:2]
            mon_abbr = datepart[2:5]
            dd = int(datepart[5:])
            mons = ["JAN","FEB","MAR","APR","MAY","JUN","JUL","AUG","SEP","OCT","NOV","DEC"]
            m = mons.index(mon_abbr) + 1
            ddate = f"{yy}-{m:02d}-{dd:02d}"
        except Exception:
            ddate = "?"
        outcome = "YES" if sv_cc == 10000 else ("NO" if sv_cc == 0 else "?")
        rows.append((ddate, t, realized, d["fees"], buy_c, sell_c, outcome))
    rows.sort()
    out_lines.append(f"| Date | Ticker | Buy | Sell | Settle | Realized | Fees |")
    out_lines.append(f"|------|--------|-----|------|--------|----------|------|")
    by_day = defaultdict(float)
    by_day_fees = defaultdict(float)
    for d, t, r, f, bc, sc, outcome in rows:
        by_day[d] += r
        by_day_fees[d] += f
        out_lines.append(f"| {d} | {t[-26:]} | {int(bc)}c | {int(sc)}c | {outcome} | {r:+.2f} | {f:.2f} |")
    out_lines.append("")
    out_lines.append("## Daily totals")
    out_lines.append("")
    out_lines.append(f"| Date | Realized | Fees | Net |")
    out_lines.append(f"|------|----------|------|-----|")
    cumulative = 0.0
    for d in sorted(by_day.keys()):
        net = by_day[d] - by_day_fees[d]
        cumulative += net
        out_lines.append(f"| {d} | {by_day[d]:+.2f} | {by_day_fees[d]:.2f} | **{net:+.2f}** (cum {cumulative:+.2f}) |")

    out_path = REPORTS / "post-mortem.md"
    out_path.write_text("\n".join(out_lines), encoding="utf-8")
    print(f"wrote {out_path}")


if __name__ == "__main__":
    main()
