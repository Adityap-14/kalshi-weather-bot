"""Kalshi flow-toxicity test (the venue we actually trade). READ-ONLY, public API.

Mirror of mm_flow_backtest.py (which ran on Polymarket): from the public trade tape on
SETTLED Kalshi markets, compute the MAKER's size-weighted P&L as the passive counterparty
to every taker, settled at the real outcome, sliced by market volume tier.

  taker buys YES @ p  -> maker SOLD yes  -> maker P&L/share = p - outcome
  taker buys NO  @ p  -> maker BOUGHT yes-> maker P&L/share = outcome - (100-p_no)... use yes_price
  outcome = 100 if result==yes else 0 (cents)

>0 in a tier = providing liquidity there is profitable (benign flow).
<0 = toxic flow. Polymarket showed: thin tiers toxic, 100k+ tier +1.29c. Does Kalshi match?
"""
from __future__ import annotations
import time, statistics as st
from collections import defaultdict
import requests

API = "https://api.elections.kalshi.com/trade-api/v2"
S = requests.Session(); S.headers["Accept"] = "application/json"
TIERS = [("thin <2k", 0, 2000), ("2k-10k", 2000, 10000), ("10k-50k", 10000, 50000), ("50k+", 50000, 10**12)]
SAMPLE_PER_TIER = 25
MAX_TRADE_PAGES = 6


def _get(path, params, tries=4):
    for i in range(tries):
        try:
            r = S.get(API + path, params=params, timeout=25)
            if r.status_code == 200:
                return r.json()
        except requests.RequestException:
            pass
        time.sleep(0.5 * (i + 1))
    return None


def settled_markets(max_pages=15):
    out, cursor = [], None
    for _ in range(max_pages):
        p = {"status": "settled", "limit": 1000}
        if cursor:
            p["cursor"] = cursor
        j = _get("/markets", p)
        if not j:
            break
        for m in j.get("markets", []):
            res = m.get("result")
            tk = m.get("ticker", "")
            if "MVE" in tk or "MULTIGAME" in tk:      # skip auto-generated parlay junk
                continue
            try:
                vol = float(m.get("volume_fp") or 0)
            except (TypeError, ValueError):
                vol = 0
            if res in ("yes", "no") and vol > 0:
                out.append((tk, vol, res))
        cursor = j.get("cursor")
        if not cursor:
            break
        time.sleep(0.2)
    return out


def market_trades(ticker):
    trades, cursor = [], None
    for _ in range(MAX_TRADE_PAGES):
        p = {"ticker": ticker, "limit": 1000}
        if cursor:
            p["cursor"] = cursor
        j = _get("/markets/trades", p)
        if not j:
            break
        trades += j.get("trades", [])
        cursor = j.get("cursor")
        if not cursor:
            break
        time.sleep(0.15)
    return trades


def main():
    mkts = settled_markets()
    print(f"settled markets with volume+result: {len(mkts)}")
    bytier = defaultdict(list)
    for tk, vol, res in mkts:
        for name, lo, hi in TIERS:
            if lo <= vol < hi:
                bytier[name].append((tk, vol, res)); break
    print("counts by tier:", {k: len(v) for k, v in bytier.items()}, "\n")

    print(f"{'tier':<12}{'mkts':>5}{'trades':>9}{'size':>10}{'maker EV c/sh':>15}")
    for name, lo, hi in TIERS:
        pool = bytier.get(name, [])
        if not pool:
            continue
        pool = sorted(pool, key=lambda x: -x[1])[:SAMPLE_PER_TIER]   # biggest in tier
        pnl_sz, tot_sz, ntr = 0.0, 0.0, 0
        for tk, vol, res in pool:
            outcome = 100 if res == "yes" else 0
            for t in market_trades(tk):
                try:
                    yp = float(t.get("yes_price_dollars")) * 100
                    cnt = float(t.get("count_fp") or 0)
                except (TypeError, ValueError):
                    continue
                if cnt <= 0:
                    continue
                side = t.get("taker_side")
                if side == "yes":          # taker bought yes -> maker sold yes
                    pnl = yp - outcome
                elif side == "no":         # taker bought no -> maker bought yes
                    pnl = outcome - yp
                else:
                    continue
                pnl_sz += pnl * cnt; tot_sz += cnt; ntr += 1
        ev = pnl_sz / tot_sz if tot_sz else float("nan")
        print(f"{name:<12}{len(pool):>5}{ntr:>9}{tot_sz:>10.0f}{ev:>+14.2f}c")
    print("\n>0 = benign flow (MM profitable in that tier); <0 = toxic. Pros compete in liquid tiers.")


if __name__ == "__main__":
    main()
