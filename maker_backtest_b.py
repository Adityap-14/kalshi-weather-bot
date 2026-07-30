"""maker_backtest_b.py — backtest VARIANT B (signal-targeted maker) vs VARIANT A (plain).

The live A/B: A rests maker bids on the cheapest liquid weather buckets; B prefers the
buckets the peak detector / Pavlov favored. This asks on the historical candle cache:
do the SIGNAL-FAVORED buckets give better maker EV (realistic fills) than the full
weather pool A draws from? Same fill + adverse-selection model as maker_backtest.py
(rest bid 8h pre-close, "realistic" = bids that ticked down/flat = the ones that fill;
risers = the winners a resting bid misses). Maker fee = 25% of taker. READ-ONLY.

Restricted to CITY_SERIES (weather) because that's all the live loops trade. Signal
tickers come from peak-signals.jsonl (base detector) + pavlov-favorite-leg.jsonl;
they are exact bucket tickers, matched against each cached market's ticker.
"""
from __future__ import annotations
import glob, json, statistics as st, math
from collections import defaultdict
import big_backtest as bb
import pavlov_agent_settle as pas
import paths

CACHE = str(paths.REPORTS / "kalshi_history")
T_H = 8
LATER_H = 6
MIN_SPREAD = 2
BANDS = [(3, 20), (20, 40), (40, 60), (60, 80), (80, 97)]
SERIES = tuple(pas.CITY_SERIES.values())   # weather series the live loops trade


def maker_fee(b):
    P = b / 100.0
    return 0.25 * 7.0 * P * (1 - P)


def taker_fee(p):
    return math.ceil(7.0 * (p / 100.0) * (1 - p / 100.0))


def signal_tickers():
    out = set()
    for name, base_only in (("peak-signals.jsonl", True), ("pavlov-favorite-leg.jsonl", False)):
        p = paths.REPORTS / name
        if not p.exists():
            continue
        for ln in p.read_text(encoding="utf-8").splitlines():
            if not ln.strip():
                continue
            try:
                r = json.loads(ln)
            except json.JSONDecodeError:
                continue
            if base_only and r.get("variant", "base") != "base":
                continue
            if r.get("ticker"):
                out.add(r["ticker"])
    return out


def _ev(rows, key):
    return st.mean(r[key] for r in rows) if rows else float("nan")


def main():
    sig = signal_tickers()
    print(f"signal bucket tickers loaded: {len(sig)}\n")
    rows = []
    for f in glob.glob(CACHE + r"\*\*.json"):
        try:
            ev = json.load(open(f, encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        ms = ev.get("markets") or []
        ct = bb.close_ts(ms)
        if not ct:
            continue
        for m in ms:
            tk = m.get("ticker", "")
            if (m.get("strike_type") != "between" or m.get("floor_strike") is None
                    or not tk.startswith(SERIES)):
                continue
            cs = m.get("candles") or []
            ask, bid = bb.ask_bid_at(cs, ct - T_H * 3600)
            _, bid_later = bb.ask_bid_at(cs, ct - LATER_H * 3600)
            if None in (ask, bid) or not (0 < bid < ask < 100):
                continue
            spread = ask - bid
            if spread < MIN_SPREAD or bid < 3:
                continue
            payout = 100 if m.get("result") == "yes" else 0
            drift = (bid_later - bid) if bid_later is not None else 0
            rows.append({"tk": tk, "bid": bid, "ask": ask, "spread": spread,
                         "payout": payout, "drift": drift, "signal": tk in sig,
                         "maker_pl": payout - bid - maker_fee(bid),
                         "taker_pl": payout - ask - taker_fee(ask)})
    n = len(rows)
    if not n:
        print("no two-sided weather buckets in cache")
        return

    def line(label, rs):
        if not rs:
            print(f"{label:<30} N=0")
            return
        wr = 100 * sum(1 for r in rs if r["payout"]) / len(rs)
        print(f"{label:<30} N={len(rs):<5} win {wr:>4.0f}%  bid {_ev(rs,'bid'):>4.0f}c  "
              f"maker EV {_ev(rs,'maker_pl'):>+6.1f}c   taker EV {_ev(rs,'taker_pl'):>+6.1f}c")

    def block(title, pool):
        opt = pool                                   # OPTIMISTIC: fill every bid
        adv = [r for r in pool if r["drift"] < 1]    # ADVERSE: only down+flat fill (miss risers)
        print(f"\n== {title}  (N={len(pool)}) ==")
        print(" OPTIMISTIC (fill all at bid):")
        line("   A full weather pool", [r for r in opt])
        line("   B signal-favored", [r for r in opt if r["signal"]])
        print(" ADVERSE (only down/flat fill — the realistic worst case):")
        line("   A full weather pool", adv)
        line("   B signal-favored", [r for r in adv if r["signal"]])

    print(f"two-sided weather buckets (spread>={MIN_SPREAD}, {T_H}h pre-close): {n}  "
          f"·  signal-favored: {sum(1 for r in rows if r['signal'])}")
    block("ALL bid sizes (3-97c)", rows)
    # what the LIVE loop would actually fill: its caps are MIN_BID=10, MAX_PRICE=40
    capped = [r for r in rows if 10 <= r["bid"] <= 39]
    block("LIVE-LOOP CAP (bid 10-39c only)", capped)

    real = [r for r in rows if r["drift"] < 1]
    print("\nBy price band (adverse fills) — maker EV  [A all | B signal]:")
    print(f"  {'band':<10}{'A N':>5}{'A mkEV':>9}{'B N':>5}{'B mkEV':>9}")
    gA = defaultdict(list)
    gB = defaultdict(list)
    for r in real:
        for lo, hi in BANDS:
            if lo <= r["bid"] < hi:
                gA[(lo, hi)].append(r)
                if r["signal"]:
                    gB[(lo, hi)].append(r)
    for lo, hi in BANDS:
        a, b = gA[(lo, hi)], gB[(lo, hi)]
        if a:
            bev = f"{_ev(b,'maker_pl'):+.1f}c" if b else "  -"
            print(f"  {f'{lo}-{hi}':<10}{len(a):>5}{_ev(a,'maker_pl'):>+8.1f}c{len(b):>5}{bev:>9}")
    print("\nNote: coarse hourly adverse-selection model + fractional maker fee (same caveats "
          "as maker_backtest.py). Signal set is exact bucket tickers from the OOS ledgers; "
          "only days both logged AND cached can match. Bound, not proof.")


if __name__ == "__main__":
    main()
