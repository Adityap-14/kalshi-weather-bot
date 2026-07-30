"""
structural_short_logger.py

Forward logger for the STRUCTURAL SHORT basket: paper-sells cheap YES asks
(2-20c) across the calibration-scan leader series + interior weather buckets,
then settles them against public Kalshi settlement and rebuilds a cohort
scoreboard. $0 forward test — no auth, no orders. Validated in-sample by
tail-sell-report.md (weather, N=7.5k) and structural-tail-sell-report.md
(leaders, N=2.2k); this builds the OOS N and measures real tail-day frequency.

Each run: (1) settle any past signals whose markets have settled, using the
market's own candles to score maker fills exactly like the backtests
(OPTI: later trade printed >= our ask; CONS: strictly above); (2) capture
today's qualifying signals from live top-of-book.

Outputs:
  C:\\Reports\\PurpleSalmon\\structural-short-signals.jsonl
  C:\\Reports\\PurpleSalmon\\structural-short-scoreboard.md

Promotion gate: pooled CONS net EV still positive at N>=150 settled across
>=15 distinct days, with no single gap day erasing more than half the
cumulative — then it earns a tiny live maker test.
"""

from __future__ import annotations

import json
import math
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from kalshi_history_puller import CITIES, _get, _to_ts, pull_candles

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

REPORTS = Path(r"C:\Reports\PurpleSalmon")
SIGNALS = REPORTS / "structural-short-signals.jsonl"
SCOREBOARD = REPORTS / "structural-short-scoreboard.md"

STRUCTURAL_SERIES = [
    "KXTRUFTSA", "KXAAAGASD", "KXUSDJPY", "KXEURUSD",
    "KXSPOTIFYD", "KXSPOTIFYGLOBALD", "KXTNOTED",
]
WEATHER_SERIES = sorted(CITIES.values())

MIN_ASK_C = 2
MAX_ASK_C = 20
MAX_HOURS_TO_CLOSE = 40        # daily markets only
TAKER_FEE_RATE = 0.07
MAKER_FEE_FRACTION = 0.25


def taker_fee_c(price_c: int) -> float:
    p = price_c / 100.0
    return math.ceil(TAKER_FEE_RATE * p * (1 - p) * 100)


def load_signals() -> list[dict]:
    rows = []
    if SIGNALS.exists():
        for ln in SIGNALS.read_text(encoding="utf-8").splitlines():
            try:
                rows.append(json.loads(ln))
            except json.JSONDecodeError:
                continue
    return rows


def save_signals(rows: list[dict]) -> None:
    with SIGNALS.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")


def _levels_to_cents(levels: list) -> list[int]:
    out = []
    for lvl in levels or []:
        try:
            out.append(round(float(lvl[0]) * 100))
        except (TypeError, ValueError, IndexError):
            continue
    return out


def _levels_to_cents_qty(levels: list) -> list[tuple[int, float]]:
    out = []
    for lvl in levels or []:
        try:
            out.append((round(float(lvl[0]) * 100), float(lvl[1])))
        except (TypeError, ValueError, IndexError):
            continue
    return out


def top_of_book(ticker: str) -> tuple[int | None, int | None, float]:
    """(yes_bid, yes_ask, ask_depth) from the live orderbook (orderbook_fp
    shape: dollar-string price levels). YES ask = 100 − best NO bid; the
    /markets list endpoint no longer returns quotes. ask_depth = contracts
    buyable within 2¢ of the best ask — i.e. the size a maker competes with."""
    d = _get(f"/markets/{ticker}/orderbook")
    ob = (d or {}).get("orderbook_fp") or (d or {}).get("orderbook") or {}
    yes_bids = _levels_to_cents(ob.get("yes_dollars") or ob.get("yes"))
    no_bids = _levels_to_cents_qty(ob.get("no_dollars") or ob.get("no"))
    bid = max(yes_bids, default=None)
    if not no_bids:
        return bid, None, 0.0
    best_no = max(p for p, _ in no_bids)
    ask = 100 - best_no
    depth = sum(q for p, q in no_bids if p >= best_no - 2)
    return bid, ask, depth


def capture(existing: list[dict]) -> int:
    """Paper-sell qualifying cheap asks from live top-of-book."""
    seen = {(r["ticker"], r["signal_date"]) for r in existing}
    today = datetime.now().date().isoformat()
    now_ts = int(time.time())
    new = 0
    for series in STRUCTURAL_SERIES + WEATHER_SERIES:
        d = _get("/markets", {"series_ticker": series, "status": "open",
                              "limit": 1000})
        for m in (d or {}).get("markets", []):
            ct = _to_ts(m.get("close_time"))
            if not ct or not (0 < ct - now_ts <= MAX_HOURS_TO_CLOSE * 3600):
                continue
            if (m["ticker"], today) in seen:
                continue
            if series in WEATHER_SERIES and (
                    m.get("floor_strike") is None or m.get("cap_strike") is None):
                continue  # weather cohort = interior buckets only (per backtest)
            bid, ask, depth = top_of_book(m["ticker"])
            if ask is None or not (MIN_ASK_C <= ask <= MAX_ASK_C):
                continue
            existing.append({
                "signal_date": today,
                "signal_ts": now_ts,
                "series": series,
                "group": "weather" if series in WEATHER_SERIES else "structural",
                "ticker": m["ticker"],
                "ask_c": ask,
                "bid_c": bid,
                "ask_depth": depth,
                "close_time": m.get("close_time"),
                "settled": False,
            })
            seen.add((m["ticker"], today))
            new += 1
    return new


def settle(rows: list[dict]) -> int:
    """Resolve past signals whose markets have settled; score both executions."""
    done = 0
    for r in rows:
        if r.get("settled"):
            continue
        ct = _to_ts(r.get("close_time"))
        if not ct or time.time() < ct + 3600:
            continue  # not closed yet (+1h settlement slack)
        d = _get(f"/markets/{r['ticker']}")
        m = (d or {}).get("market") or {}
        if m.get("result") not in ("yes", "no"):
            continue  # settles later (e.g. CLI report next morning) — retry next run
        won_yes = m["result"] == "yes"
        ask = r["ask_c"]

        candles = pull_candles(r["series"], r["ticker"], r["signal_ts"], ct)
        highs = []
        for c in candles:
            if (c.get("end_period_ts") or 0) <= r["signal_ts"]:
                continue
            v = (c.get("price") or {}).get("high_dollars")
            if v is not None:
                try:
                    highs.append(round(float(v) * 100))
                except (TypeError, ValueError):
                    continue
        payout = 100 if won_yes else 0
        maker_fee = taker_fee_c(ask) * MAKER_FEE_FRACTION
        r["settled"] = True
        r["settled_yes"] = won_yes
        r["opti_filled"] = any(h >= ask for h in highs)
        r["cons_filled"] = any(h > ask for h in highs)
        r["taker_net_c"] = (round(r["bid_c"] - taker_fee_c(r["bid_c"]) - payout, 1)
                            if r.get("bid_c") else None)
        r["maker_net_c"] = round(ask - maker_fee - payout, 1)
        done += 1
    return done


def cohort(rows: list[dict], label: str) -> str:
    n = len(rows)
    if not n:
        return f"- {label}: no settled signals yet"
    opti = [r["maker_net_c"] for r in rows if r["opti_filled"]]
    cons = [r["maker_net_c"] for r in rows if r["cons_filled"]]
    yes_pct = 100 * sum(1 for r in rows if r["settled_yes"]) / n
    return (f"- {label}: **{n}** signals  ·  settled YES {yes_pct:.1f}%  ·  "
            f"OPTI {sum(opti) / n:+.1f}¢/sig (fill {100 * len(opti) // n}%, "
            f"tot {sum(opti) / 100:+.2f})  ·  "
            f"CONS {sum(cons) / n:+.1f}¢/sig (tot {sum(cons) / 100:+.2f})")


def _depth_line(rows: list[dict]) -> str:
    depths = sorted(r["ask_depth"] for r in rows if r.get("ask_depth") is not None)
    if not depths:
        return "- no depth data yet (capture added 6/12)"
    med = depths[len(depths) // 2]
    return (f"- {len(depths)} signals with depth  ·  median {med:.0f} contracts  "
            f"·  mean {sum(depths) / len(depths):.0f}  ·  "
            f"min/max {depths[0]:.0f}/{depths[-1]:.0f}")


def write_scoreboard(rows: list[dict]) -> None:
    settled = [r for r in rows if r.get("settled")]
    pending = [r for r in rows if not r.get("settled")]
    days = sorted({r["signal_date"] for r in settled})

    lines = [
        "# Structural Short — Forward Scoreboard (OOS)",
        "",
        f"Generated {datetime.now().isoformat(timespec='seconds')}  ·  "
        f"settled {len(settled)} / pending {len(pending)}  ·  "
        f"days {len(days)}",
        "",
        "**$0 forward paper test.** Sell 1 YES at the logged top-of-book on every "
        f"{MIN_ASK_C}-{MAX_ASK_C}¢ ask in the basket (structural leaders + interior "
        "weather buckets). Maker rest at ask; fills scored from the market's own "
        "candles after the signal (OPTI >= ask, CONS > ask), fee = ¼ taker. "
        "Gate: pooled CONS positive at N>=150 over >=15 days, no gap-day wipeout.",
        "",
        "## Capacity (logged top-of-book depth within 2¢ of ask)",
        "",
        _depth_line(rows),
        "",
        "## Cohorts (settled only)",
        "",
        cohort(settled, "POOLED"),
        cohort([r for r in settled if r["group"] == "structural"], "structural series"),
        cohort([r for r in settled if r["group"] == "weather"], "weather interiors"),
        "",
    ]
    for series in STRUCTURAL_SERIES:
        lines.append(cohort([r for r in settled if r["series"] == series], series))
    lines += ["", "## Gap days (any signal that lost ≥ 50¢)", ""]
    gaps = [r for r in settled if r["settled_yes"] and r["maker_net_c"] <= -50]
    if not gaps:
        lines.append("(none yet — tail risk unobserved, NOT absent)")
    for r in gaps:
        lines.append(f"- {r['signal_date']} {r['ticker']} ask {r['ask_c']}¢ "
                     f"→ {r['maker_net_c']:+.0f}¢")
    SCOREBOARD.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    rows = load_signals()
    n_settled = settle(rows)
    n_new = capture(rows)
    save_signals(rows)
    write_scoreboard(rows)
    print(f"[ok] settled {n_settled}, captured {n_new} new "
          f"(total {len(rows)}) -> {SCOREBOARD}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
