"""De-biased wallet skill test: ONE volume-weighted record per (wallet, market,
outcome). READ-ONLY.

Fixes the magnitude-inflation flaw in wallet_skill.py: a skilled wallet that buys
the same winning position 15 times is ONE correlated event, not 15. Here we collapse
all of a wallet's buys of the same position into a single VWAP-priced observation,
then repeat the TRAIN/TEST persistence test. If persistence SURVIVES this (despite the
added per-wallet noise), the underground-whale edge is robust, not an artifact.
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

MAX_MARKETS = 800
VOL_FLOOR = 20000.0
MIN_POS = 10     # min distinct positions (wallet,market,outcome) to evaluate a wallet
MIN_SPLIT = 4    # min positions in each of train/test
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
    while len(out) < MAX_MARKETS and offset < 12000:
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
            out.append({"cond": m.get("conditionId"), "win_idx": wi})
            if len(out) >= MAX_MARKETS:
                break
        offset += 100
        time.sleep(0.08)
    print(f"  kept {len(out)} resolved liquid markets (scanned {scanned})")
    return out


def main():
    mkts = {mk["cond"]: mk["win_idx"] for mk in closed_markets()}
    # position[(wallet,cond,oi)] = [sum_size, sum_size*price, min_ts, win]
    pos = {}
    for i, (cond, wi) in enumerate(mkts.items()):
        trades = _get(TRADES, {"market": cond, "limit": 1000})
        if not isinstance(trades, list):
            continue
        for t in trades:
            if t.get("side") != "BUY":
                continue
            price = float(t.get("price") or 0)
            size = float(t.get("size") or 0)
            oi = t.get("outcomeIndex"); w = t.get("proxyWallet")
            if oi is None or not w or size <= 0 or not (0 < price < 1):
                continue
            k = (w, cond, int(oi))
            ts = t.get("timestamp") or 0
            if k not in pos:
                pos[k] = [0.0, 0.0, ts, int(oi) == wi]
            p = pos[k]
            p[0] += size; p[1] += size * price; p[2] = min(p[2], ts)
        if i % 100 == 0:
            print(f"  ...{i} markets, {len(pos)} positions")
        time.sleep(0.04)

    # collapse to per-wallet list of independent positions
    wallet = defaultdict(list)
    for (w, cond, oi), (ssize, snotional, ts, win) in pos.items():
        vwap = snotional / ssize
        wallet[w].append({"ts": ts, "edge": (100 if win else 0) - vwap * 100})
    report(wallet)


def avg(xs):
    return (len(xs), sum(xs) / len(xs)) if xs else (0, 0.0)


def report(wallet):
    L = ["# De-biased Wallet Skill (one VWAP record per position)", ""]
    elig = {w: ps for w, ps in wallet.items() if len(ps) >= MIN_POS}
    L.append(f"Wallets total: {len(wallet)}. With >={MIN_POS} distinct positions: {len(elig)}.")
    rows = []
    for w, ps in elig.items():
        ps = sorted(ps, key=lambda x: x["ts"])
        mid = len(ps) // 2
        tr, te = ps[:mid], ps[mid:]
        if len(tr) < MIN_SPLIT or len(te) < MIN_SPLIT:
            continue
        rows.append({"tr": st.mean(x["edge"] for x in tr),
                     "te": st.mean(x["edge"] for x in te)})
    L.append(f"Evaluable wallets (>= {MIN_SPLIT} positions in BOTH halves): {len(rows)}")
    L.append("")
    if rows:
        trp = [r for r in rows if r["tr"] > 0]
        trn = [r for r in rows if r["tr"] <= 0]
        L.append("## Persistence (de-biased) — the key test")
        L.append("| TRAIN group | wallets | avg TEST edge ¢ |")
        L.append("|-------------|---------|-----------------|")
        L.append(f"| TRAIN-positive | {len(trp)} | {avg([r['te'] for r in trp])[1]:+.1f} |")
        L.append(f"| TRAIN-negative | {len(trn)} | {avg([r['te'] for r in trn])[1]:+.1f} |")
        L.append("")
        top = sorted(rows, key=lambda r: -r["tr"])[:max(5, len(rows) // 10)]
        L.append(f"## Top TRAIN-decile (N={len(top)}): TEST edge {avg([r['te'] for r in top])[1]:+.1f}¢")
        try:
            corr = st.correlation([r["tr"] for r in rows], [r["te"] for r in rows])
            L.append("")
            L.append(f"Train→Test correlation: {corr:+.2f} (was +0.35 un-de-biased; "
                     ">0.2 = real persistence survives de-biasing).")
        except Exception:
            pass
    out = r"C:\Reports\PurpleSalmon\wallet-skill-dedup-report.md"
    open(out, "w", encoding="utf-8").write("\n".join(L))
    print("\n".join(L).replace("¢", "c").replace("→", "->").replace("≥", ">=")
          .replace("−", "-").encode("ascii", "replace").decode())
    print(f"\nWrote {out}")


if __name__ == "__main__":
    main()
