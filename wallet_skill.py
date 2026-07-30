"""Underground-whale finder: wallet-level skill persistence + copy drift. READ-ONLY.

Tests the right version of copy-trading: find wallets that are SKILLED (their edge
PERSISTS out-of-sample, not lucky) and UNDER-THE-RADAR (their trades are followed by
gradual favorable drift, so a copier has room). On-chain tape carries proxyWallet.

Method:
  - Pull resolved liquid markets + full trade tapes (Polymarket public API).
  - Per BUY trade: realized edge ¢ = (100 if won else 0) - price*100; plus copy price
    at +60s and +300s from later trades on the same token.
  - Group by wallet; split each wallet's trades TRAIN(early)/TEST(late) by date.
  - PERSISTENCE: do wallets that were +EV in TRAIN stay +EV in TEST? (skill vs luck)
  - For TRAIN-skilled wallets: TEST own-edge AND copy-at-60s edge (is it copyable?).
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
MIN_TRADES = 15          # min buys for a wallet to be evaluated
MIN_SPLIT = 6            # min trades in each of train/test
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
    mkts = closed_markets()
    wallet = defaultdict(list)   # wallet -> [trade dicts]
    for i, mk in enumerate(mkts):
        trades = _get(TRADES, {"market": mk["cond"], "limit": 1000})
        if not isinstance(trades, list):
            continue
        by_asset = defaultdict(list)
        for t in trades:
            by_asset[t.get("asset")].append(t)
        for a in by_asset:
            by_asset[a].sort(key=lambda x: x.get("timestamp") or 0)
        for t in trades:
            if t.get("side") != "BUY":
                continue
            price = float(t.get("price") or 0)
            oi = t.get("outcomeIndex")
            w = t.get("proxyWallet")
            if oi is None or not w or not (0 < price < 1):
                continue
            win = int(oi) == mk["win_idx"]
            ct = t.get("timestamp") or 0
            seq = by_asset[t.get("asset")]
            def later_price(sec):
                ls = [x for x in seq if (x.get("timestamp") or 0) >= ct + sec]
                return float(ls[0].get("price") or 0) if ls else None
            wallet[w].append({
                "ts": ct, "price": price, "win": win,
                "edge": (100 if win else 0) - price * 100,
                "c60": later_price(60), "c300": later_price(300),
            })
        if i % 100 == 0:
            print(f"  ...{i} markets, {len(wallet)} wallets")
        time.sleep(0.04)
    report(wallet)


def avg(xs):
    xs = [x for x in xs if x is not None]
    return (len(xs), sum(xs) / len(xs)) if xs else (0, 0.0)


def report(wallet):
    L = ["# Underground-Whale: wallet skill persistence + copy drift", ""]
    elig = {w: ts for w, ts in wallet.items() if len(ts) >= MIN_TRADES}
    L.append(f"Wallets total: {len(wallet)}. With >={MIN_TRADES} buys: {len(elig)}.")
    L.append("")

    # split each wallet train/test by its own median time; need MIN_SPLIT each
    rows = []
    for w, ts in elig.items():
        ts = sorted(ts, key=lambda x: x["ts"])
        mid = len(ts) // 2
        tr, te = ts[:mid], ts[mid:]
        if len(tr) < MIN_SPLIT or len(te) < MIN_SPLIT:
            continue
        rows.append({
            "w": w,
            "tr_edge": st.mean(x["edge"] for x in tr), "tr_n": len(tr),
            "te_edge": st.mean(x["edge"] for x in te), "te_n": len(te),
            "te_copy60": avg([x["c60"] is not None and ((100 if x["win"] else 0) - x["c60"] * 100) or None for x in te])[1],
        })
    L.append(f"Wallets with >= {MIN_SPLIT} trades in BOTH train & test: {len(rows)}")
    L.append("")

    if rows:
        # PERSISTENCE: do TRAIN-positive wallets stay positive in TEST?
        tr_pos = [r for r in rows if r["tr_edge"] > 0]
        tr_neg = [r for r in rows if r["tr_edge"] <= 0]
        _, te_of_pos = avg([r["te_edge"] for r in tr_pos])
        _, te_of_neg = avg([r["te_edge"] for r in tr_neg])
        L.append("## Persistence (skill vs luck) — the key test")
        L.append("| TRAIN group | wallets | their avg TEST edge ¢ |")
        L.append("|-------------|---------|-----------------------|")
        L.append(f"| TRAIN-positive wallets | {len(tr_pos)} | {te_of_pos:+.1f} |")
        L.append(f"| TRAIN-negative wallets | {len(tr_neg)} | {te_of_neg:+.1f} |")
        L.append("")
        L.append("If TRAIN-positive wallets have clearly HIGHER TEST edge than "
                 "TRAIN-negative → skill persists (real). If ~equal → it was luck.")
        L.append("")
        # top TRAIN wallets -> TEST own + copy
        top = sorted(rows, key=lambda r: -r["tr_edge"])[:max(5, len(rows) // 10)]
        _, top_te = avg([r["te_edge"] for r in top])
        _, top_copy = avg([r["te_copy60"] for r in top])
        L.append(f"## Top TRAIN-decile wallets (N={len(top)}): "
                 f"TEST own-edge {top_te:+.1f}¢, TEST copy@60s {top_copy:+.1f}¢")
        L.append("(Own-edge = if you WERE them; copy@60s = realistic follower entry.)")
        # correlation
        try:
            corr = st.correlation([r["tr_edge"] for r in rows], [r["te_edge"] for r in rows])
            L.append("")
            L.append(f"Train→Test edge correlation across wallets: {corr:+.2f} "
                     "(>0.2 = meaningful skill persistence).")
        except Exception:
            pass

    out = r"C:\Reports\PurpleSalmon\wallet-skill-report.md"
    open(out, "w", encoding="utf-8").write("\n".join(L))
    print("\n".join(L).replace("¢", "c").replace("→", "->").replace("≥", ">=")
          .replace("−", "-").encode("ascii", "replace").decode())
    print(f"\nWrote {out}")


if __name__ == "__main__":
    main()
