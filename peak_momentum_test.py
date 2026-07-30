"""Is there tradeable intraday MOMENTUM in weather bucket prices, or are they martingales?
READ-ONLY, uses the local candle cache (no API).

Buy-low-sell-high (directional swing) only works if price moves are predictable:
  - positive autocorrelation -> momentum -> a rise predicts a rise (trend-follow works)
  - negative -> mean reversion -> a dip predicts a bounce (buy-dips works)
  - ~0 -> random walk / martingale -> no directional edge, dead.

For every weather between-bucket we build the mid-price series from the candles, take
period-to-period changes, and measure (1) lag-1 autocorrelation, and (2) the conditional
next-move after an up-move vs a down-move. Anything tradeable must beat the round-trip
spread cost. Prices pinned <5c or >95c are dropped (settlement pin, not tradeable).
"""
from __future__ import annotations
import glob, json, statistics as st, math
import pavlov_agent_settle as pas
import paths

CACHE = str(paths.REPORTS / "kalshi_history")
SERIES = tuple(pas.CITY_SERIES.values())
K = 3                      # define a "move" as >= 3c
ROUND_TRIP = 3            # buy ask / sell bid friction (cents), rough


def cents(d, *path):
    cur = d
    for k in path:
        cur = (cur or {}).get(k) if isinstance(cur, dict) else None
    try:
        return round(float(cur) * 100) if cur is not None else None
    except (TypeError, ValueError):
        return None


def main():
    pairs = []                      # (prev_change, next_change)
    series_count = 0
    for f in glob.glob(CACHE + r"\*\*.json"):
        try:
            ev = json.load(open(f, encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        for m in ev.get("markets") or []:
            tk = m.get("ticker", "")
            if m.get("strike_type") != "between" or not tk.startswith(SERIES):
                continue
            mids = []
            for c in sorted(m.get("candles") or [], key=lambda x: x.get("end_period_ts", 0)):
                b, a = cents(c, "yes_bid", "close_dollars"), cents(c, "yes_ask", "close_dollars")
                if b is None or a is None:
                    continue
                mid = (b + a) / 2
                if 5 <= mid <= 95:           # drop settlement-pinned periods
                    mids.append(mid)
            if len(mids) < 4:
                continue
            series_count += 1
            chg = [mids[i + 1] - mids[i] for i in range(len(mids) - 1)]
            for i in range(len(chg) - 1):
                pairs.append((chg[i], chg[i + 1]))
    n = len(pairs)
    if n < 30:
        print(f"too few pairs ({n})")
        return
    xs = [p[0] for p in pairs]
    ys = [p[1] for p in pairs]
    mx, my = st.mean(xs), st.mean(ys)
    cov = sum((x - mx) * (y - my) for x, y in pairs) / n
    sx, sy = st.pstdev(xs), st.pstdev(ys)
    corr = cov / (sx * sy) if sx and sy else 0

    ups = [y for x, y in pairs if x >= K]
    downs = [y for x, y in pairs if x <= -K]
    print(f"weather buckets analyzed: {series_count}  ·  change-pairs: {n}")
    print(f"per-period mid change std: {sx:.1f}c\n")
    print(f"LAG-1 AUTOCORRELATION of price changes: {corr:+.3f}")
    print("  (~0 = random walk/martingale = no tradeable drift;")
    print("   >+0.1 = momentum;  <-0.1 = mean reversion)\n")
    print(f"after an UP move (>=+{K}c):   next change avg {st.mean(ups):+.2f}c   (N={len(ups)})")
    print(f"after a DOWN move (<=-{K}c):  next change avg {st.mean(downs):+.2f}c   (N={len(downs)})")
    print(f"\nround-trip spread/fee cost to trade either: ~{ROUND_TRIP}c")
    edge = max(abs(st.mean(ups)), abs(st.mean(downs)))
    print(f"best directional follow-through {edge:.2f}c vs {ROUND_TRIP}c cost -> "
          f"{'TRADEABLE' if edge > ROUND_TRIP else 'NOT tradeable (drift < cost)'}")


if __name__ == "__main__":
    main()
