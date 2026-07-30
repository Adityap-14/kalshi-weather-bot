r"""Build a canonical local trade ledger from live-trades.jsonl.

Writes:
- C:\Reports\PurpleSalmon\trade-ledger.jsonl
- C:\Reports\PurpleSalmon\trade-ledger.md

The ledger uses real fees when order responses logged them. Older exit events
did not store the sell response, so those rows are marked with unknown exit fees
instead of silently reporting perfect fee coverage.
"""

import json
import re
from collections import defaultdict
from pathlib import Path

REPORTS = Path(r"C:\Reports\PurpleSalmon")
OUT_JSONL = REPORTS / "trade-ledger.jsonl"
OUT_MD = REPORTS / "trade-ledger.md"


def load_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except Exception:
            pass
    return rows


def _float(v, default: float = 0.0) -> float:
    if v is None:
        return default
    try:
        return float(v)
    except Exception:
        return default


def _price_c(order: dict, fallback: dict | None = None) -> float | None:
    fallback = fallback or {}
    for src in (order, fallback):
        if src.get("yes_price_dollars") is not None:
            return round(_float(src.get("yes_price_dollars")) * 100, 4)
        if src.get("yes_price") is not None:
            return round(_float(src.get("yes_price")), 4)
    return None


def _count(order: dict, fallback: dict | None = None) -> float:
    fallback = fallback or {}
    for src in (order, fallback):
        for key in ("fill_count_fp", "initial_count_fp", "count_fp", "count"):
            if src.get(key) is not None:
                return _float(src.get(key))
    return 0.0


def _fees(order: dict) -> tuple[float, bool]:
    keys = ("taker_fees_dollars", "maker_fees_dollars", "fee_cost")
    present = any(order.get(k) is not None for k in keys)
    return round(sum(_float(order.get(k)) for k in keys), 6), present


def _date_from_ticker(ticker: str) -> str | None:
    try:
        part = ticker.split("-")[1]
        yy = int(part[:2]) + 2000
        mon = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN",
               "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"].index(part[2:5]) + 1
        dd = int(part[5:])
        return f"{yy:04d}-{mon:02d}-{dd:02d}"
    except Exception:
        return None


def _leg_from_ticker(ticker: str) -> str | None:
    m = re.search(r"-B(\d+(?:\.5)?)$", ticker or "")
    if not m:
        return None
    floor = int(float(m.group(1)))
    return f"{floor}-{floor + 1}"


def settlement_map() -> dict[str, float]:
    """Local settlement map from maxwell-audit files: ticker -> dollars/contract."""
    out: dict[str, float] = {}
    for p in REPORTS.glob("20*/maxwell-audit.json"):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        for city in (data.get("cities") or {}).values():
            for leg in city.get("all_legs") or []:
                ticker = leg.get("ticker")
                if not ticker:
                    continue
                if leg.get("settlement_dollars") is not None:
                    out[ticker] = _float(leg.get("settlement_dollars"))
                elif leg.get("settlement_value_centicents") is not None:
                    out[ticker] = _float(leg.get("settlement_value_centicents")) / 10000.0
    return out


def build_rows() -> list[dict]:
    settlements = settlement_map()
    outcomes = {
        (r.get("date"), r.get("ticker")): r
        for r in load_jsonl(REPORTS / "pick-outcomes.jsonl")
    }
    rows = []

    for folder in sorted(p for p in REPORTS.glob("20*") if p.is_dir()):
        day = folder.name
        events = load_jsonl(folder / "live-trades.jsonl")
        pending_exit_attempt: dict[str, dict] = {}
        exits_by_ticker: dict[str, list[dict]] = defaultdict(list)
        entries: list[dict] = []

        for ev in events:
            typ = ev.get("type")
            ticker = ev.get("ticker")
            if typ in ("ORDER_PLACED", "ARB_PLACED") and ticker:
                order = ((ev.get("response") or {}).get("order") or {})
                entries.append({"event": ev, "order": order})
            elif typ in ("EXIT_ATTEMPT", "FAST_EXIT_ATTEMPT") and ticker:
                pending_exit_attempt[ticker] = ev
            elif typ in ("EXIT_PLACED", "FAST_EXIT_PLACED") and ticker:
                attempt = pending_exit_attempt.get(ticker) or {}
                order = ((ev.get("response") or {}).get("order") or {})
                attempt_order = attempt.get("order") or {}
                fees, fees_known = _fees(order)
                exits_by_ticker[ticker].append({
                    "ts": ev.get("ts"),
                    "type": typ,
                    "order_id": ev.get("order_id"),
                    "reason": ev.get("reason") or attempt.get("reason"),
                    "price_c": _price_c(order, attempt_order),
                    "count": _count(order, attempt_order),
                    "fees_dollars": fees,
                    "fees_known": fees_known,
                })

        for entry in entries:
            ev = entry["event"]
            order = entry["order"]
            ticker = ev.get("ticker")
            buy_fees, buy_fees_known = _fees(order)
            buy_count = _count(order, ev.get("order") or {})
            buy_price_c = _price_c(order, ev.get("order") or {})
            buy_cost = (buy_price_c or 0) * buy_count / 100.0

            exit_ev = None
            if exits_by_ticker.get(ticker):
                exit_ev = exits_by_ticker[ticker].pop(0)

            sell_count = min(exit_ev["count"], buy_count) if exit_ev else 0.0
            sell_price_c = exit_ev["price_c"] if exit_ev else None
            sell_revenue = (sell_price_c or 0) * sell_count / 100.0
            unsold_count = max(buy_count - sell_count, 0.0)
            settlement = settlements.get(ticker)
            settlement_credit = (settlement * unsold_count) if settlement is not None else 0.0
            sell_fees = exit_ev["fees_dollars"] if exit_ev else 0.0
            fees_known = buy_fees_known and (not exit_ev or exit_ev["fees_known"])

            net_pl = None
            status = "open"
            if exit_ev:
                status = "exited"
                net_pl = sell_revenue - buy_cost - buy_fees - sell_fees
            if settlement is not None:
                status = "settled" if not exit_ev else "exited_settled"
                net_pl = sell_revenue + settlement_credit - buy_cost - buy_fees - sell_fees

            pl_source = "orders"
            outcome = outcomes.get((day, ticker))
            if outcome and outcome.get("realized_pl") is not None:
                # Historical exit order responses were not logged, so placed
                # exit orders are not a reliable fill source. The settled
                # pick-outcomes row carries the realized trade P&L before fees;
                # subtract whatever fees we can prove from order responses.
                gross_realized = _float(outcome.get("realized_pl"))
                net_pl = gross_realized - buy_fees - sell_fees
                status = "settled"
                pl_source = "pick_outcomes"
                if outcome.get("exit_price_c") is not None:
                    sell_price_c = _float(outcome.get("exit_price_c"))
                if outcome.get("fill_count") is not None:
                    buy_count = _float(outcome.get("fill_count"), buy_count)
                    sell_count = buy_count if sell_price_c is not None else sell_count

            rows.append({
                "date": day,
                "city": ev.get("city"),
                "ticker": ticker,
                "leg": _leg_from_ticker(ticker),
                "entry_type": ev.get("type"),
                "entry_order_id": ev.get("order_id") or order.get("order_id"),
                "entry_ts": ev.get("ts"),
                "buy_price_c": buy_price_c,
                "buy_count": buy_count,
                "buy_cost_dollars": round(buy_cost, 4),
                "buy_fees_dollars": buy_fees,
                "exit_order_id": (exit_ev or {}).get("order_id"),
                "exit_ts": (exit_ev or {}).get("ts"),
                "exit_reason": (exit_ev or {}).get("reason"),
                "sell_price_c": sell_price_c,
                "sell_count": sell_count,
                "sell_revenue_dollars": round(sell_revenue, 4),
                "sell_fees_dollars": sell_fees,
                "settlement_dollars": settlement,
                "settlement_credit_dollars": round(settlement_credit, 4),
                "fees_dollars": round(buy_fees + sell_fees, 6),
                "fees_known": fees_known,
                "status": status,
                "pl_source": pl_source,
                "net_pl_dollars": None if net_pl is None else round(net_pl, 4),
            })

    return rows


def write_outputs(rows: list[dict]) -> None:
    OUT_JSONL.write_text(
        "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows),
        encoding="utf-8",
    )

    by_day: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_day[r["date"]].append(r)

    lines = ["# Trade Ledger", ""]
    lines.append("| Date | Trades | Known P&L | Fees | Unknown-fee rows |")
    lines.append("|------|--------|-----------|------|------------------|")
    total_pl = 0.0
    total_fees = 0.0
    for day in sorted(by_day):
        day_rows = by_day[day]
        known = [r for r in day_rows if r.get("net_pl_dollars") is not None]
        pl = sum(float(r["net_pl_dollars"]) for r in known)
        fees = sum(float(r.get("fees_dollars") or 0) for r in day_rows)
        unknown = sum(1 for r in day_rows if not r.get("fees_known"))
        total_pl += pl
        total_fees += fees
        lines.append(f"| {day} | {len(day_rows)} | ${pl:+.2f} | ${fees:.2f} | {unknown} |")
    lines.append(f"| **TOTAL** | **{len(rows)}** | **${total_pl:+.2f}** | **${total_fees:.2f}** |  |")
    lines.append("")
    lines.append("Rows with unknown fees are historical exits whose order response was not logged.")
    OUT_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    rows = build_rows()
    write_outputs(rows)
    known_pl = sum(float(r["net_pl_dollars"]) for r in rows if r.get("net_pl_dollars") is not None)
    fees = sum(float(r.get("fees_dollars") or 0) for r in rows)
    print(f"[ok] wrote {OUT_JSONL} ({len(rows)} rows)")
    print(f"[ok] wrote {OUT_MD}  known P&L=${known_pl:+.2f} fees=${fees:.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
