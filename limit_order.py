"""Limit-order entry test. READ-ONLY.

Every prior test bought at the ASK (taker) and lost ~the spread. This tests entering
the favorite via a LIMIT order at the bid/mid (maker) — you save the spread IF filled.
But: you only fill when the price comes DOWN to you (adverse selection — those dips
often mean the bucket is losing), and you MISS the ones that run up (the winners).

For each event's favorite bucket at H=12: compare taker entry (ask) vs limit entry
(at bid / mid / bid-3), where a limit fills only if a later candle's ask drops to it.
Report fill rate, net EV of filled limits vs taker, and win% filled vs missed
(adverse-selection check). Train/test.
"""

from __future__ import annotations

import glob
import json
import statistics as st

import big_backtest as bb

CACHE = r"C:\Reports\PurpleSalmon\kalshi_history"
H = 12


def events():
    for f in glob.glob(CACHE + r"\*\*.json"):
        try:
            yield json.load(open(f, encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue


def main():
    rows = []
    for ev in events():
        ms = [m for m in ev["markets"] if m.get("strike_type") == "between" and m.get("floor_strike") is not None]
        ct = bb.close_ts(ev["markets"])
        if ct is None or len(ms) < 3:
            continue
        t0 = ct - H * 3600
        best = None
        for m in ms:
            a, b = bb.ask_bid_at(m.get("candles") or [], t0)
            if a is not None and b is not None and 0 < a < 100 and (best is None or a > best[1]):
                best = (m, a, b)
        if best is None:
            continue
        fav, a0, b0 = best
        won = fav.get("result") == "yes"
        # future asks after t0 (does the offer come down to our limit?)
        future_asks = [bb._cents(c, "yes_ask") for c in (fav.get("candles") or [])
                       if (c.get("end_period_ts") or 0) > t0]
        future_asks = [x for x in future_asks if x is not None and 0 < x < 100]
        min_future = min(future_asks) if future_asks else a0
        rows.append({"date": ev.get("event", ""), "won": won, "ask": a0, "bid": b0,
                     "min_future_ask": min_future})
    report(rows)


def fee(p):
    return bb.fee_cents(p)


def report(rows):
    rd = sorted(rows, key=lambda r: r["date"]); mid = len(rd) // 2
    train_ids = set(id(r) for r in rd[:mid])

    def block(rs, name):
        L = [f"### {name} (N={len(rs)})"]
        # taker baseline
        tk = [(100 if r["won"] else 0) - r["ask"] - fee(r["ask"]) for r in rs]
        L.append(f"- TAKER (buy at ask): EV {st.mean(tk):+.1f}¢, avg ask {st.mean(r['ask'] for r in rs):.0f}, win {100*sum(r['won'] for r in rs)/len(rs):.0f}%")
        for lab, lim in [("bid", lambda r: r["bid"]), ("mid", lambda r: (r["ask"] + r["bid"]) // 2), ("bid-3", lambda r: r["bid"] - 3)]:
            filled = [r for r in rs if r["min_future_ask"] <= lim(r) and 0 < lim(r) < 100]
            if not filled:
                L.append(f"- LIMIT @{lab}: 0 fills"); continue
            nets = [(100 if r["won"] else 0) - lim(r) - fee(lim(r)) for r in filled]
            fillrate = 100 * len(filled) / len(rs)
            winf = 100 * sum(r["won"] for r in filled) / len(filled)
            missed = [r for r in rs if r not in filled]
            winm = 100 * sum(r["won"] for r in missed) / len(missed) if missed else 0
            L.append(f"- LIMIT @{lab}: fill {fillrate:.0f}%, EV {st.mean(nets):+.1f}¢, "
                     f"win-if-filled {winf:.0f}% vs win-if-MISSED {winm:.0f}%")
        return L

    out = ["# Limit-Order Entry Test (favorite bucket, H=12)", ""]
    out += block(rows, "ALL")
    out += [""]
    out += block([r for r in rows if id(r) in train_ids], "TRAIN")
    out += [""]
    out += block([r for r in rows if id(r) not in train_ids], "TEST")
    out += ["", "## Read",
            "If LIMIT EV > TAKER EV in BOTH train and test, the spread-saving beats the "
            "adverse selection -> real edge. KEY tell: win-if-filled << win-if-MISSED means "
            "you fill the losers and miss the winners (adverse selection) — the maker's curse."]
    open(r"C:\Reports\PurpleSalmon\limit-order-report.md", "w", encoding="utf-8").write("\n".join(out))
    print("\n".join(out).replace("¢", "c").replace("−", "-").replace("->", "->").encode("ascii", "replace").decode())
    print("\nWrote limit-order-report.md")


if __name__ == "__main__":
    main()
