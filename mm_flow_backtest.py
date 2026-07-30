"""Market-making flow-toxicity backtest on Polymarket. READ-ONLY.

Two mirror questions, one computation, from the public trade tape on resolved markets:

  MAKER side: the passive counterparty to EVERY taker (sell when they buy, buy when
  they sell, at the executed price, settled at the real outcome). The size-weighted
  P&L = spread captured MINUS adverse selection = the market-making edge.
    maker P&L/share = (price - outcome) if taker BUY else (outcome - price)
    >0 -> flow uninformed, MM works.  <0 -> flow toxic, MM loses.

  TAKER side ("buy ~80c as it converges"): do BUY trades at 0.70-0.90 win MORE than
  their price implies (underpriced convergence = edge) or exactly at it (fair)?

Polymarket fees ~0. Sliced by market volume tier (niche vs liquid).
"""

from __future__ import annotations

import json
import time
from collections import defaultdict

import requests

GAMMA = "https://gamma-api.polymarket.com/markets"
TRADES = "https://data-api.polymarket.com/trades"
S = requests.Session(); S.headers["Accept"] = "application/json"

MAX_MARKETS = 800
VOL_FLOOR = 5000.0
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


def closed_markets():
    out, offset, scanned = [], 0, 0
    while len(out) < MAX_MARKETS and offset < 14000:
        d = _get(GAMMA, {"closed": "true", "limit": 100, "offset": offset,
                         "order": "volume", "ascending": "false"})
        if not d:
            break
        for m in d:
            scanned += 1
            vol = float(m.get("volume") or 0)
            if vol < VOL_FLOOR:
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
            out.append({"cond": m.get("conditionId"), "win_idx": wi, "vol": vol})
            if len(out) >= MAX_MARKETS:
                break
        offset += 100
        time.sleep(0.08)
    print(f"  kept {len(out)} resolved markets (scanned {scanned})")
    return out


def main():
    mkts = closed_markets()
    # maker accumulators by volume tier
    tiers = {"5k-25k": [0.0, 0.0], "25k-100k": [0.0, 0.0], "100k+": [0.0, 0.0],
             "ALL": [0.0, 0.0]}  # [sum_pnl, sum_size]
    conv = defaultdict(lambda: [0, 0])  # taker buy price band -> [n, wins]
    n_tr = 0
    for i, mk in enumerate(mkts):
        trades = _get(TRADES, {"market": mk["cond"], "limit": 1000})
        if not isinstance(trades, list):
            continue
        vol = mk["vol"]
        tier = "5k-25k" if vol < 25000 else ("25k-100k" if vol < 100000 else "100k+")
        for t in trades:
            side = t.get("side"); price = float(t.get("price") or 0)
            size = float(t.get("size") or 0); oi = t.get("outcomeIndex")
            if oi is None or size <= 0 or not (0 < price < 1):
                continue
            win = 1 if int(oi) == mk["win_idx"] else 0
            n_tr += 1
            # maker is the counterparty
            mk_pnl = (price - win) if side == "BUY" else (win - price)
            for key in (tier, "ALL"):
                tiers[key][0] += mk_pnl * size
                tiers[key][1] += size
            # taker-buy convergence calibration
            if side == "BUY" and 0.70 <= price <= 0.90:
                b = conv[int(price * 10) / 10]
                b[0] += 1; b[1] += win
        if i % 100 == 0:
            print(f"  ...{i} markets, {n_tr} trades")
        time.sleep(0.04)
    report(tiers, conv, n_tr)


def report(tiers, conv, n_tr):
    L = ["# Market-Making Flow-Toxicity + Convergence Backtest (Polymarket)", ""]
    L.append(f"Trades processed: {n_tr}. Maker P&L = passive counterparty to every "
             "taker, size-weighted, settled at real outcome. >0 = MM edge; <0 = toxic flow.")
    L.append("")
    L.append("## Market-making edge by market liquidity tier")
    L.append("| Volume tier | Maker EV ¢/share | Σsize |")
    L.append("|-------------|------------------|-------|")
    for key in ("5k-25k", "25k-100k", "100k+", "ALL"):
        pnl, sz = tiers[key]
        ev = (pnl / sz * 100) if sz else 0.0
        L.append(f"| {key} | {ev:+.2f} | {sz:,.0f} |")
    L.append("")
    L.append("(+ = providing liquidity in that tier is profitable; the niche/low-vol "
             "tier is the retail MM target — is its flow benign or toxic?)")
    L.append("")
    L.append("## 'Buy ~80¢ as it converges' — taker BUY calibration (0.70-0.90)")
    L.append("| Buy price ~ | N | Win% | Taker EV ¢ |")
    L.append("|-------------|---|------|------------|")
    for p in sorted(conv):
        n, w = conv[p]
        if not n:
            continue
        wr = 100 * w / n
        ev = wr - p * 100  # fee ~0 on poly
        L.append(f"| {p:.1f}0 | {n} | {wr:.0f}% | {ev:+.1f} |")
    L.append("")
    L.append("Win% > price ⇒ convergence buys underpriced (edge). Win% ≈ price ⇒ fair.")
    out = r"C:\Reports\PurpleSalmon\mm-flow-report.md"
    open(out, "w", encoding="utf-8").write("\n".join(L))
    print("\n".join(L).replace("¢", "c").replace("Σ", "sum ").replace("⇒", "=>")
          .replace("≈", "~").replace("−", "-").encode("ascii", "replace").decode())
    print(f"\nWrote {out}")


if __name__ == "__main__":
    main()
