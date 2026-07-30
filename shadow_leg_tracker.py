"""
shadow_leg_tracker.py — actual leg vs market-consensus leg comparison.

Every pipeline tick, for each ORDER_PLACED today:
  1. Find the highest-bid leg within Maxwell's box at the time of entry
     (the "consensus leg" — what the market thought most likely)
  2. Track both legs through the day using live kalshi-prices.json
  3. Compute running mark-to-market P&L for each
  4. Write shadow-legs-summary.md and append to shadow-legs.jsonl

This answers "would we have done better buying the leg the market preferred?"
and drives the LEG_REPRICE_OVERRIDE logic in live_trader.py.
"""

import json
import sys
from datetime import date, datetime
from pathlib import Path

REPORTS_ROOT = Path(r"C:\Reports\PurpleSalmon")


def today_dir() -> Path:
    return REPORTS_ROOT / date.today().isoformat()


def load_json(path: Path) -> dict | None:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def load_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except Exception:
            pass
    return rows


def price_at_entry(history: list[dict], ticker: str, entry_ts: str) -> dict | None:
    """Latest history snapshot at or before entry_ts for ticker."""
    best = None
    for row in history:
        if row.get("ticker") != ticker:
            continue
        if row.get("ts", "") <= entry_ts:
            best = row
    return best


def consensus_leg(kalshi: dict, city: str, box_floor: float, box_ceiling: float,
                  exclude_ticker: str) -> dict | None:
    """Highest-bid leg within Maxwell's box, excluding the actual leg."""
    city_data = (kalshi.get("by_city") or {}).get(city, {})
    best: dict | None = None
    best_bid = -1
    for m in city_data.get("markets") or []:
        if m.get("strike_type") != "between":
            continue
        floor = m.get("floor_strike")
        cap = m.get("cap_strike")
        if floor is None or cap is None:
            continue
        if float(floor) < box_floor or float(cap) > box_ceiling:
            continue
        if m.get("ticker") == exclude_ticker:
            continue
        bid = m.get("yes_bid_cents") or 0
        if bid > best_bid:
            best_bid = bid
            best = m
    return best


def pl(fill_c: int | None, bid_now_c: int | None, count: int) -> float | None:
    if fill_c is None or bid_now_c is None:
        return None
    return round((bid_now_c - fill_c) * count / 100, 2)


def main() -> int:
    td = today_dir()
    trades = load_jsonl(td / "live-trades.jsonl")
    history = load_jsonl(td / "kalshi-history.jsonl")
    kalshi = load_json(td / "kalshi-prices.json") or {}
    decisions_raw = load_json(td / "decisions.json") or {}
    dec_by_city = {p["city"]: p for p in decisions_raw.get("positions", [])}

    entries = [t for t in trades if t.get("type") == "ORDER_PLACED"]
    if not entries:
        print("[shadow-legs] no ORDER_PLACED events today")
        return 0

    rows = []
    summary = [f"# Shadow Leg Tracker — {date.today().isoformat()}\n",
               f"_as of {datetime.now().strftime('%H:%M')}_\n"]

    for entry in entries:
        city = entry.get("city", "?")
        actual_ticker = entry.get("ticker", "")
        entry_ts = entry.get("ts", "")

        order = (entry.get("response") or {}).get("order") or {}
        actual_fill_c = int(round(float(order.get("yes_price_dollars") or 0) * 100)) or None
        count = int(float(order.get("fill_count_fp") or 4))

        dec = dec_by_city.get(city, {})
        box_floor = dec.get("box_floor_f")
        box_ceiling = dec.get("box_ceiling_f")
        if box_floor is None or box_ceiling is None:
            continue

        # Current price of actual leg
        actual_now = (kalshi.get("by_ticker") or {}).get(actual_ticker) or {}
        actual_bid_now = actual_now.get("yes_bid_cents")

        # Consensus leg at entry time: find highest-bid alternative from history
        # First get today's candidates from current prices to identify the ticker,
        # then look up that ticker's price at entry time from history.
        c_leg = consensus_leg(kalshi, city, box_floor, box_ceiling, actual_ticker)
        c_ticker = (c_leg or {}).get("ticker")
        c_bid_now = (c_leg or {}).get("yes_bid_cents")

        # Entry price for consensus leg = ask price at the time of our actual entry
        c_at_entry = price_at_entry(history, c_ticker, entry_ts) if c_ticker else None
        c_entry_c = (c_at_entry or {}).get("yes_ask_cents")

        actual_pl = pl(actual_fill_c, actual_bid_now, count)
        c_pl = pl(c_entry_c, c_bid_now, count)
        delta = round(c_pl - actual_pl, 2) if actual_pl is not None and c_pl is not None else None

        row = {
            "ts": datetime.now().isoformat(timespec="seconds"),
            "city": city,
            "box": f"{int(box_floor)}-{int(box_ceiling)}F",
            "actual_ticker": actual_ticker,
            "actual_fill_c": actual_fill_c,
            "actual_bid_now_c": actual_bid_now,
            "actual_pl": actual_pl,
            "consensus_ticker": c_ticker,
            "consensus_entry_c": c_entry_c,
            "consensus_bid_now_c": c_bid_now,
            "consensus_pl": c_pl,
            "delta_consensus_vs_actual": delta,
        }
        rows.append(row)

        ap_str = f"${actual_pl:+.2f}" if actual_pl is not None else "?"
        cp_str = f"${c_pl:+.2f}" if c_pl is not None else "?"
        d_str = (f"${delta:+.2f}" if delta is not None else "?")
        verdict = ""
        if delta is not None:
            verdict = "CONSENSUS BETTER" if delta > 0.05 else ("TIE" if abs(delta) <= 0.05 else "ACTUAL BETTER")

        summary.append(f"## {city}  (box {int(box_floor)}–{int(box_ceiling)}°F, {count} contracts)")
        summary.append(f"- **Actual**    `{actual_ticker}` fill {actual_fill_c}¢ → bid {actual_bid_now}¢ | **{ap_str}**")
        summary.append(f"- **Consensus** `{c_ticker}` entry {c_entry_c}¢ → bid {c_bid_now}¢ | **{cp_str}**")
        summary.append(f"- **Delta** {d_str}  _{verdict}_")
        summary.append("")

    (td / "shadow-legs-summary.md").write_text("\n".join(summary), encoding="utf-8")

    log_path = td / "shadow-legs.jsonl"
    with log_path.open("a", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row) + "\n")

    print(f"[shadow-legs] {len(rows)} positions")
    for row in rows:
        ap = f"${row['actual_pl']:+.2f}" if row["actual_pl"] is not None else "?"
        cp = f"${row['consensus_pl']:+.2f}" if row["consensus_pl"] is not None else "?"
        d = f"${row['delta_consensus_vs_actual']:+.2f}" if row["delta_consensus_vs_actual"] is not None else "?"
        print(f"  {row['city']}: actual={ap}  consensus={cp}  delta={d}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
