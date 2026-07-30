"""Whale-copy backtest on Polymarket public data. READ-ONLY.

Tests the "copy large trades" strategy (your Telegram bot = large on-chain buys):
  1. Are large buys INFORMED?  realized win% of large BUYs vs the price they paid.
  2. Can you COPY it?  price ~5 min after the whale trade vs their fill — is there
     drift left to capture, or has it already moved past you (or it fades)?

Pulls recently-RESOLVED liquid event markets (gamma) + their trade tape (data-api),
finds large buys, joins to the known outcome, and reconstructs post-trade price from
later trades on the same outcome token. Polymarket charges ~0 trading fee.

Excludes high-frequency crypto "up or down" noise markets.
"""

from __future__ import annotations

import json
import time
from collections import defaultdict

import requests

GAMMA = "https://gamma-api.polymarket.com/markets"
TRADES = "https://data-api.polymarket.com/trades"
S = requests.Session()
S.headers["Accept"] = "application/json"

MIN_NOTIONAL = 500.0     # $ size to count as a "whale" trade
MAX_MARKETS = 200
DRIFT_SECS = 300         # copy 5 minutes after the whale
NOISE = ("up-or-down", "up-or-down-", "-et", "hourly")  # crypto micro-market slugs


def _get(url, params, tries=4):
    for i in range(tries):
        try:
            r = S.get(url, params=params, timeout=30)
        except requests.RequestException:
            time.sleep(1.0)
            continue
        if r.status_code == 429:
            time.sleep(1.3 * (i + 1))
            continue
        if r.status_code >= 400:
            return None
        return r.json()
    return None


def closed_markets():
    out, offset = [], 0
    while len(out) < MAX_MARKETS:
        d = _get(GAMMA, {"closed": "true", "limit": 100, "offset": offset,
                         "order": "volume", "ascending": "false"})
        if not d:
            break
        for m in d:
            slug = (m.get("slug") or "").lower()
            title = (m.get("question") or "").lower()
            if any(k in slug for k in NOISE) or "up or down" in title:
                continue
            try:
                prices = json.loads(m.get("outcomePrices") or "[]")
            except (json.JSONDecodeError, TypeError):
                continue
            if len(prices) != 2:
                continue
            win_idx = 0 if float(prices[0]) > 0.5 else 1
            if abs(float(prices[win_idx]) - 1.0) > 0.01:
                continue  # not cleanly resolved
            out.append({"cond": m.get("conditionId"), "win_idx": win_idx,
                        "slug": slug, "vol": float(m.get("volume") or 0)})
            if len(out) >= MAX_MARKETS:
                break
        offset += 100
        time.sleep(0.1)
    return out


def market_trades(cond):
    d = _get(TRADES, {"market": cond, "limit": 1000})
    return d if isinstance(d, list) else []


def main():
    mkts = closed_markets()
    print(f"resolved liquid event markets: {len(mkts)}")
    whale, copy = [], []   # (net_cents, win)
    n_whale = 0
    for mk in mkts:
        trades = market_trades(mk["cond"])
        if not trades:
            continue
        # group trades by outcome token to reconstruct post-trade price
        by_asset = defaultdict(list)
        for t in trades:
            by_asset[t.get("asset")].append(t)
        for a in by_asset:
            by_asset[a].sort(key=lambda x: x.get("timestamp") or 0)
        for t in trades:
            if t.get("side") != "BUY":
                continue
            size = float(t.get("size") or 0)
            price = float(t.get("price") or 0)
            if size * price < MIN_NOTIONAL or not (0 < price < 1):
                continue
            oi = t.get("outcomeIndex")
            if oi is None:
                continue
            win = int(oi) == mk["win_idx"]
            n_whale += 1
            whale.append(((100 if win else 0) - price * 100, win, price))
            # copy price ~DRIFT_SECS later on same asset
            seq = by_asset[t.get("asset")]
            ct = t.get("timestamp") or 0
            later = [x for x in seq if (x.get("timestamp") or 0) >= ct + DRIFT_SECS]
            if later:
                cp = float(later[0].get("price") or 0)
                if 0 < cp < 1:
                    copy.append(((100 if win else 0) - cp * 100, win, price))
        time.sleep(0.05)
    report(whale, copy, n_whale)


def agg(rows):
    n = len(rows)
    if not n:
        return (0, 0.0, 0.0)
    return (n, 100 * sum(1 for r in rows if r[1]) / n, sum(r[0] for r in rows) / n)


def report(whale, copy, n_whale):
    L = ["# Whale-Copy Backtest (Polymarket, large buys on resolved event markets)", ""]
    L.append(f"Large BUYs (>= ${MIN_NOTIONAL:.0f} notional) found: {n_whale}. "
             f"Copy = enter ~{DRIFT_SECS//60}min after the whale. Fees ~0 on Polymarket.")
    L.append("")
    L.append("## By the whale's ENTRY price (the key cut)")
    L.append("High-price bands = buying near-certain favorites (no real edge, just the "
             "certainty premium). The real question: do whale buys in UNCERTAIN bands "
             "(20-70¢) win more than their price implies?")
    L.append("| Whale entry price | Whale N | Whale win% | Whale EV ¢ | Copy N | Copy EV ¢ |")
    L.append("|-------------------|---------|------------|------------|--------|-----------|")
    for lo, hi in [(0.02, 0.20), (0.20, 0.40), (0.40, 0.60), (0.60, 0.80), (0.80, 0.98)]:
        wsub = [r for r in whale if lo <= r[2] < hi]
        csub = [r for r in copy if lo <= r[2] < hi]
        wn, ww, wev = agg(wsub)
        cn, _cw, cev = agg(csub)
        L.append(f"| {lo:.2f}-{hi:.2f} | {wn} | {ww:.0f}% | {wev:+.1f} | {cn} | {cev:+.1f} |")
    L.append("")
    wn, ww, wev = agg(whale)
    cn, cw, cev = agg(copy)
    L.append(f"Overall: whale N={wn} win {ww:.0f}% EV {wev:+.1f}¢; "
             f"copy N={cn} win {cw:.0f}% EV {cev:+.1f}¢.")
    L.append("")
    L.append("## Read")
    L.append("- If the only positive band is 0.80+ → it's just late favorite-buying, "
             "NOT a copy edge (the 95% win headline is this trap).")
    L.append("- If 0.20-0.70 bands show win% >> entry price → large buys are genuinely "
             "informed there, and IF copy EV stays positive, the strategy is real.")
    out = r"C:\Reports\PurpleSalmon\whale-copy-report.md"
    open(out, "w", encoding="utf-8").write("\n".join(L))
    print("\n".join(L).replace("¢", "c").replace("≈", "~").replace("→", "->")
          .replace("≥", ">=").replace("−", "-").encode("ascii", "replace").decode())
    print(f"\nWrote {out}")


if __name__ == "__main__":
    main()
