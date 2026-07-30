"""De-biased favorite-longshot test on Polymarket. READ-ONLY.

The raw "buy at 80c" scan (+10.7c) oversampled winners (winners linger at high
prices; losers blow through them). This removes that bias: ONE observation per
(market, outcome) = the token's price at a FIXED time before resolution, settled at
the real outcome. Then calibrate (price -> realized win%) and split TRAIN/TEST by date.

If favorites (priced ~0.65-0.85 at decision time) still win MORE than their price
implies, out-of-sample, the favorite-longshot edge is real and executable (fee-free,
taker, simple). If it collapses to calibrated, it was the aggregation artifact.
"""

from __future__ import annotations

import json
import statistics as st
import time
from collections import defaultdict

import requests

GAMMA = "https://gamma-api.polymarket.com/markets"
TRADES = "https://data-api.polymarket.com/trades"
S = requests.Session(); S.headers["Accept"] = "application/json"

MAX_MARKETS = 1000
VOL_FLOOR = 5000.0
DECISION_H = 24      # price snapshot this many hours before resolution
NOISE = ("up-or-down", "hourly", "-et-")


def _get(url, params, tries=4):
    for i in range(tries):
        try:
            r = S.get(url, params=params, timeout=30)
        except requests.RequestException:
            time.sleep(1.0); continue
        if r.status_code == 429:
            time.sleep(1.3 * (i + 1)); continue
        if r.status_code >= 400:
            return None
        return r.json()
    return None


def _ts(s):
    import datetime as dt
    try:
        return int(dt.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp())
    except (TypeError, ValueError, AttributeError):
        return None


def closed_markets():
    out, offset, scanned = [], 0, 0
    while len(out) < MAX_MARKETS and offset < 16000:
        d = _get(GAMMA, {"closed": "true", "limit": 100, "offset": offset,
                         "order": "volume", "ascending": "false"})
        if not d:
            break
        for m in d:
            scanned += 1
            if float(m.get("volume") or 0) < VOL_FLOOR:
                continue
            slug = (m.get("slug") or "").lower()
            if any(k in slug for k in NOISE) or "up or down" in (m.get("question") or "").lower():
                continue
            try:
                prices = json.loads(m.get("outcomePrices") or "[]")
            except (json.JSONDecodeError, TypeError):
                continue
            if len(prices) != 2:
                continue
            wi = 0 if float(prices[0]) > 0.5 else 1
            if abs(float(prices[wi]) - 1.0) > 0.01:
                continue
            ct = _ts(m.get("closedTime") or m.get("endDate"))
            if ct is None:
                continue
            out.append({"cond": m.get("conditionId"), "win_idx": wi, "ct": ct})
            if len(out) >= MAX_MARKETS:
                break
        offset += 100
        time.sleep(0.08)
    print(f"  kept {len(out)} resolved markets (scanned {scanned})")
    return out


def main():
    mkts = closed_markets()
    recs = []   # one per (market, outcome): {price, win, ct}
    for i, mk in enumerate(mkts):
        trades = _get(TRADES, {"market": mk["cond"], "limit": 1000})
        if not isinstance(trades, list):
            continue
        target = mk["ct"] - DECISION_H * 3600
        # last trade price per outcome at/before target
        last = {}
        for t in sorted(trades, key=lambda x: x.get("timestamp") or 0):
            ts = t.get("timestamp") or 0
            oi = t.get("outcomeIndex"); price = float(t.get("price") or 0)
            if oi is None or not (0 < price < 1):
                continue
            if ts <= target:
                last[int(oi)] = price
        for oi, price in last.items():
            recs.append({"price": price, "win": int(oi == mk["win_idx"]), "ct": mk["ct"]})
        if i % 100 == 0:
            print(f"  ...{i} markets, {len(recs)} token-observations")
        time.sleep(0.04)
    report(recs)


def calib(rows):
    out = []
    for lo, hi in [(0.05, 0.20), (0.20, 0.35), (0.35, 0.50), (0.50, 0.65),
                   (0.65, 0.80), (0.80, 0.95)]:
        sub = [r for r in rows if lo <= r["price"] < hi]
        n = len(sub)
        if not n:
            out.append((lo, hi, 0, 0, 0, 0)); continue
        avg = st.mean(r["price"] for r in sub) * 100
        wr = 100 * sum(r["win"] for r in sub) / n
        ev = wr - avg  # buy EV, fee ~0
        out.append((lo, hi, n, avg, wr, ev))
    return out


def report(recs):
    L = ["# De-biased Favorite-Longshot (one obs per market-outcome)", ""]
    L.append(f"Token-observations (price {DECISION_H}h pre-resolution): {len(recs)}.")
    dated = sorted(recs, key=lambda r: r["ct"]); mid = len(dated) // 2
    train, test = dated[:mid], dated[mid:]
    for name, rows in [("ALL", recs), ("TRAIN (early)", train), ("TEST (late)", test)]:
        L.append("")
        L.append(f"## {name} (N={len(rows)})")
        L.append("| Price band | N | Avg price ¢ | Realized win% | Buy EV ¢ |")
        L.append("|------------|---|-------------|---------------|----------|")
        for lo, hi, n, avg, wr, ev in calib(rows):
            if not n:
                L.append(f"| {lo:.2f}-{hi:.2f} | 0 | - | - | - |"); continue
            L.append(f"| {lo:.2f}-{hi:.2f} | {n} | {avg:.0f} | {wr:.0f}% | {ev:+.1f} |")
    L.append("")
    L.append("## Read")
    L.append("Favorite-longshot edge is REAL only if the favorite bands (0.65-0.95) show "
             "Buy EV clearly > 0 in BOTH train AND test. If win% ~ price (EV~0) once "
             "de-biased, the +10.7c raw scan was the winners-linger artifact.")
    out = r"C:\Reports\PurpleSalmon\favorite-longshot-report.md"
    open(out, "w", encoding="utf-8").write("\n".join(L))
    print("\n".join(L).replace("¢", "c").replace("~", "~").replace("−", "-").encode("ascii", "replace").decode())
    print(f"\nWrote {out}")


if __name__ == "__main__":
    main()
