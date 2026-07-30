"""Whale-copy backtest v2: scaled, slippage-aware, out-of-sample. READ-ONLY.

Upgrades over v1:
  - Pull far more resolved liquid markets (volume-floored) to grow the informed-band N.
  - Model REALISTIC copy slippage (you cross the spread + your own impact): sweep
    0/1/2/3c added to the post-lag price.
  - TRAIN/TEST split by market resolution date (pick on train, judge on test).
  - Concentration check (is the edge a few markets?) and notional-size tiers.

Core question: copying large BUYs made in the UNCERTAIN band (~0.35-0.75), entered
~5min later at a realistic fill — is it +EV out-of-sample after slippage?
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

MIN_NOTIONAL = 500.0
MAX_MARKETS = 1000
VOL_FLOOR = 20000.0
DRIFT_SECS = 300
LIVE_LO, LIVE_HI = 0.30, 0.85     # only "uncertain" entries
CORE_LO, CORE_HI = 0.35, 0.75     # the informed band we judge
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
            vol = float(m.get("volume") or 0)
            if vol < VOL_FLOOR:
                continue  # skip thin markets, keep scanning
            slug = (m.get("slug") or "").lower()
            if any(k in slug for k in NOISE) or "up or down" in (m.get("question") or "").lower():
                continue
            try:
                prices = json.loads(m.get("outcomePrices") or "[]")
            except (json.JSONDecodeError, TypeError):
                continue
            if len(prices) != 2:
                continue
            win_idx = 0 if float(prices[0]) > 0.5 else 1
            if abs(float(prices[win_idx]) - 1.0) > 0.01:
                continue
            ct = m.get("closedTime") or m.get("endDate") or ""
            out.append({"cond": m.get("conditionId"), "win_idx": win_idx,
                        "closed": ct, "vol": vol, "slug": slug})
            if len(out) >= MAX_MARKETS:
                break
        offset += 100
        time.sleep(0.08)
    print(f"  scanned {scanned} markets, kept {len(out)} liquid resolved")
    return out


def main():
    mkts = closed_markets()
    print(f"resolved liquid markets pulled: {len(mkts)}")
    recs = []
    for i, mk in enumerate(mkts):
        trades = _get(TRADES, {"market": mk["cond"], "limit": 1000})
        if not isinstance(trades, list) or not trades:
            time.sleep(0.04); continue
        by_asset = defaultdict(list)
        for t in trades:
            by_asset[t.get("asset")].append(t)
        for a in by_asset:
            by_asset[a].sort(key=lambda x: x.get("timestamp") or 0)
        for t in trades:
            if t.get("side") != "BUY":
                continue
            size = float(t.get("size") or 0); price = float(t.get("price") or 0)
            if size * price < MIN_NOTIONAL or not (LIVE_LO <= price <= LIVE_HI):
                continue
            oi = t.get("outcomeIndex")
            if oi is None:
                continue
            win = int(oi) == mk["win_idx"]
            seq = by_asset[t.get("asset")]; ct = t.get("timestamp") or 0
            later = [x for x in seq if (x.get("timestamp") or 0) >= ct + DRIFT_SECS]
            copy_price = float(later[0].get("price") or 0) if later else None
            recs.append({"price": price, "win": win, "copy_price": copy_price,
                         "notional": size * price, "closed": mk["closed"],
                         "cond": mk["cond"]})
        if i % 100 == 0:
            print(f"  ...{i} markets, {len(recs)} live-band whale buys so far")
        time.sleep(0.04)
    report(recs)


def copy_ev(rows, slip):
    out = []
    for r in rows:
        cp = r["copy_price"]
        if cp is None or not (0 < cp < 1):
            continue
        out.append((100 if r["win"] else 0) - (cp * 100 + slip))
    return (len(out), (sum(out) / len(out)) if out else 0.0)


def win_ev(rows):
    n = len(rows)
    if not n:
        return (0, 0.0, 0.0)
    return (n, 100 * sum(1 for r in rows if r["win"]) / n,
            sum((100 if r["win"] else 0) - r["price"] * 100 for r in rows) / n)


def report(recs):
    L = ["# Whale-Copy v2 — scaled / slippage / out-of-sample", ""]
    L.append(f"Live-band (price {LIVE_LO}-{LIVE_HI}) large BUYs: {len(recs)}.")
    L.append("")
    L.append("## By entry price band (whale's own fill)")
    L.append("| Band | N | Win% | Whale EV ¢ |")
    L.append("|------|---|------|------------|")
    for lo, hi in [(0.30, 0.45), (0.45, 0.55), (0.55, 0.70), (0.70, 0.85)]:
        n, w, ev = win_ev([r for r in recs if lo <= r["price"] < hi])
        L.append(f"| {lo:.2f}-{hi:.2f} | {n} | {w:.0f}% | {ev:+.1f} |")
    L.append("")

    core = [r for r in recs if CORE_LO <= r["price"] <= CORE_HI]
    # train/test split by closed date
    dated = sorted([r for r in core if r["closed"]], key=lambda r: r["closed"])
    mid = len(dated) // 2
    train, test = dated[:mid], dated[mid:]
    L.append(f"## Core informed band ({CORE_LO}-{CORE_HI}) — copy EV vs slippage")
    L.append("| Set | N(win) | Whale EV ¢ | Copy slip0 | slip1 | slip2 | slip3 |")
    L.append("|-----|--------|------------|-----------|-------|-------|-------|")
    for name, rows in [("ALL", core), ("TRAIN(early)", train), ("TEST(late)", test)]:
        wn, ww, wev = win_ev(rows)
        c0 = copy_ev(rows, 0)[1]; c1 = copy_ev(rows, 1)[1]
        c2 = copy_ev(rows, 2)[1]; c3 = copy_ev(rows, 3)[1]
        cN = copy_ev(rows, 0)[0]
        L.append(f"| {name} | {wn}({cN}) | {wev:+.1f} | {c0:+.1f} | {c1:+.1f} | "
                 f"{c2:+.1f} | {c3:+.1f} |")
    L.append("")

    # concentration
    bym = defaultdict(float)
    for r in core:
        cp = r["copy_price"]
        if cp and 0 < cp < 1:
            bym[r["cond"]] += (100 if r["win"] else 0) - (cp * 100 + 2)
    tot = sum(bym.values())
    if bym and tot != 0:
        top = sorted(bym.values(), reverse=True)
        L.append(f"## Concentration (copy @ slip2): {len(bym)} markets, total {tot:+.0f}¢; "
                 f"top market = {top[0]/tot*100:.0f}% of net, top 3 = "
                 f"{sum(top[:3])/tot*100:.0f}%.")
        L.append("")

    # notional tiers
    L.append("## By whale size (copy @ slip2, core band)")
    L.append("| Min notional | N | Copy EV ¢ |")
    L.append("|--------------|---|-----------|")
    for thr in (500, 1500, 5000):
        sub = [r for r in core if r["notional"] >= thr]
        n, ev = copy_ev(sub, 2)
        L.append(f"| ${thr} | {n} | {ev:+.1f} |")
    L.append("")
    L.append("## Verdict rule")
    L.append("REAL edge only if TEST(late) copy EV stays clearly positive at slip 2-3¢ "
             "AND the edge isn't concentrated in 1-3 markets. Otherwise it's the "
             "small-sample/selection mirage we've killed before.")

    out = r"C:\Reports\PurpleSalmon\whale-copy-v2-report.md"
    open(out, "w", encoding="utf-8").write("\n".join(L))
    print("\n".join(L).replace("¢", "c").replace("−", "-").encode("ascii", "replace").decode())
    print(f"\nWrote {out}")


if __name__ == "__main__":
    main()
