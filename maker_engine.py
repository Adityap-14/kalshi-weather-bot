"""maker_engine.py — per-fill, queue-adjusted maker backtest. Runs A and B on ONE ruler.

Rebuilds the engine behind the prior "+0.9c/fill" result (which was an unsaved inline
sim) so variant A (plain, all weather buckets) and variant B (signal-favored buckets)
are measured the SAME way — fixing the earlier apples-to-oranges where B got the cruder
snapshot tool.

FILL MODEL (buy-at-bid maker): walk every candle of every weather between-bucket. We
rest a bid at that period's opening best bid. A maker BUY fills when a seller crosses
down to us — proxied by the period's traded LOW reaching our bid with real volume.
  - OPTIMISTIC: fill 1 contract whenever the bid is touched (no queue).
  - QUEUE-ADJ:  we sit behind ~QUEUE_DEPTH contracts; fill only if the period's volume
    is enough to clear the queue ahead of us (vol >= QUEUE_DEPTH).
Held to settlement: payout 100c if the bucket resolved yes else 0. Maker fee = 1/4 taker.
Taker EV (buy at the ask, always fills) shown for contrast on the same candles.

Signal set = exact bucket tickers from peak-signals.jsonl (base detector) +
pavlov-favorite-leg.jsonl. Weather only (what the live loops trade). READ-ONLY.
"""
from __future__ import annotations
import glob, json, math, statistics as st
import pavlov_agent_settle as pas
import paths

CACHE = str(paths.REPORTS / "kalshi_history")
SERIES = tuple(pas.CITY_SERIES.values())
QUEUE_DEPTH = 74          # contracts resting ahead of us (memory: observed median ~74)
LOOP_LO, LOOP_HI = 10, 39  # the live loop's bid caps (MIN_BID, MAX_PRICE-1)


def cents(d, *path):
    cur = d
    for k in path:
        cur = (cur or {}).get(k) if isinstance(cur, dict) else None
    if cur is None:
        return None
    try:
        return round(float(cur) * 100)
    except (TypeError, ValueError):
        return None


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


def collect():
    """One row per simulated maker FILL event."""
    sig = signal_tickers()
    fills = []
    for f in glob.glob(CACHE + r"\*\*.json"):
        try:
            ev = json.load(open(f, encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        for m in ev.get("markets") or []:
            tk = m.get("ticker", "")
            if (m.get("strike_type") != "between" or m.get("floor_strike") is None
                    or not tk.startswith(SERIES) or m.get("result") not in ("yes", "no")):
                continue
            payout = 100 if m["result"] == "yes" else 0
            is_sig = tk in sig
            for cnd in m.get("candles") or []:
                bid = cents(cnd, "yes_bid", "open_dollars")
                ask = cents(cnd, "yes_ask", "open_dollars")
                low = cents(cnd, "price", "low_dollars")
                try:
                    vol = float(cnd.get("volume_fp") or 0)
                except (TypeError, ValueError):
                    vol = 0.0
                if bid is None or low is None or vol <= 0 or not (0 < bid < 100):
                    continue
                if low > bid:                 # seller never reached our bid -> no maker fill
                    continue
                fills.append({
                    "tk": tk, "signal": is_sig, "bid": bid, "vol": vol, "payout": payout,
                    "ts": cnd.get("end_period_ts", 0),
                    "maker_pl": payout - bid - maker_fee(bid),
                    "taker_pl": (payout - ask - taker_fee(ask)) if ask else None,
                    "queue_ok": vol >= QUEUE_DEPTH,
                })
    return fills


def per_bucket(fills, queue):
    """Collapse to ONE fill per bucket = the FIRST candle the bid was hit (and, if queue,
    the first that also clears the queue). This is what the live loop really does: fill
    once, then hold to settlement — vs the per-fill view which counts every hour."""
    best = {}
    for r in fills:
        if queue and not r["queue_ok"]:
            continue
        cur = best.get(r["tk"])
        if cur is None or r["ts"] < cur["ts"]:
            best[r["tk"]] = r
    return list(best.values())


def _row(label, rows):
    if not rows:
        return f"{label:<26} N=0"
    n = len(rows)
    wr = 100 * sum(1 for r in rows if r["payout"]) / n
    se = math.sqrt((wr / 100) * (1 - wr / 100) / n) * 100
    mk = st.mean(r["maker_pl"] for r in rows)
    tk = [r["taker_pl"] for r in rows if r["taker_pl"] is not None]
    sigma = mk / se if se else 0
    return (f"{label:<26} N={n:<6} win {wr:>4.0f}%  fill {st.mean(r['bid'] for r in rows):>4.0f}c  "
            f"maker {mk:>+5.1f}c ({sigma:>+4.1f}sig)  taker {st.mean(tk) if tk else float('nan'):>+5.1f}c")


def report(fills):
    L = ["# Maker Engine — per-fill, queue-adjusted (A vs B on one ruler)", "",
         f"Generated {__import__('datetime').datetime.now().isoformat(timespec='seconds')}", "",
         f"Buy-at-bid maker fills across weather between-buckets. QUEUE_DEPTH={QUEUE_DEPTH}. "
         "OPTIMISTIC = fill on any bid touch; QUEUE-ADJ = only when period volume clears the "
         "queue ahead. Held to settlement, maker fee 1/4 taker. A=all weather, B=signal-favored.", ""]

    def block(title, pool):
        opt_f, q_f = pool, [r for r in pool if r["queue_ok"]]
        opt_b, q_b = per_bucket(pool, queue=False), per_bucket(pool, queue=True)
        L.append(f"## {title}")
        L.append("```")
        L.append(f"PER-BUCKET (fill once + hold — what the loop does):  buckets {len(opt_b)}")
        L.append("  " + _row("A all weather", q_b))
        L.append("  " + _row("B signal-favored", [r for r in q_b if r["signal"]]))
        L.append(f"per-fill (every hour, overcounts winners — context only):  fills {len(q_f)}")
        L.append("  " + _row("A all weather", q_f))
        L.append("  " + _row("B signal-favored", [r for r in q_f if r["signal"]]))
        L.append("```")
        L.append("")

    block("ALL bid sizes", fills)
    block(f"LIVE-LOOP CAP (bid {LOOP_LO}-{LOOP_HI}c)",
          [r for r in fills if LOOP_LO <= r["bid"] <= LOOP_HI])

    out = paths.REPORTS / "maker-engine-report.md"
    out.write_text("\n".join(L) + "\n", encoding="utf-8")
    print("\n".join(L))
    print(f"\n-> {out}")


if __name__ == "__main__":
    fills = collect()
    print(f"collected {len(fills)} maker-fill events "
          f"({sum(1 for r in fills if r['signal'])} signal-favored)\n")
    report(fills)
