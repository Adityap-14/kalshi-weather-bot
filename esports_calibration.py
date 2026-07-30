"""Esports market efficiency gate (Polymarket). READ-ONLY.

Before building any model, check whether esports match-winner prices are even
inefficient. Pull resolved esports markets + trade tapes, take the PRE-MATCH price
(last trade >= LEAD hours before settlement), calibrate vs the real outcome, one obs
per match, train/test split.

  - If calibrated (realized win% ~ price) -> efficient, a model won't beat it -> stop.
  - If a price band is systematically off OOS -> exploitable, build the model next.
Also flags liquidity: how many markets even have a tradeable pre-match price.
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

ES = ["esports", "valorant", "league of legends", "lck", "lpl", " lec", " lcs",
      "dota", "counter-strike", "cs2", "vct", "rocket league", "overwatch",
      "call of duty", " iem ", "blast"]
LEAD_H = 4              # pre-match price = last trade this many hours before close
MAX = 800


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


def find_markets():
    out, off = [], 0
    while off < 9000 and len(out) < MAX:
        d = _get(GAMMA, {"closed": "true", "limit": 100, "offset": off,
                         "order": "volume", "ascending": "false"})
        if not d:
            break
        for m in d:
            q = (m.get("question") or "").lower(); slug = (m.get("slug") or "").lower()
            if not any(k in q or k in slug for k in ES):
                continue
            try:
                op = json.loads(m.get("outcomePrices") or "[]")
            except (json.JSONDecodeError, TypeError):
                continue
            if len(op) != 2:
                continue
            wi = 0 if float(op[0]) > 0.5 else 1
            if abs(float(op[wi]) - 1.0) > 0.01:
                continue
            ct = _ts(m.get("closedTime") or m.get("endDate"))
            if ct is None:
                continue
            out.append({"cond": m.get("conditionId"), "win_idx": wi, "ct": ct})
            if len(out) >= MAX:
                break
        off += 100
        time.sleep(0.05)
    return out


def main():
    mkts = find_markets()
    print(f"esports resolved 2-outcome markets: {len(mkts)}")
    recs = []
    no_price = 0
    for i, mk in enumerate(mkts):
        trades = _get(TRADES, {"market": mk["cond"], "limit": 1000})
        if not isinstance(trades, list) or not trades:
            no_price += 1; continue
        target = mk["ct"] - LEAD_H * 3600
        pre = [t for t in sorted(trades, key=lambda x: x.get("timestamp") or 0)
               if (t.get("timestamp") or 0) <= target and t.get("outcomeIndex") is not None
               and 0 < float(t.get("price") or 0) < 1]
        if not pre:
            no_price += 1; continue
        t = pre[-1]
        price = float(t["price"]); oi = int(t["outcomeIndex"])
        recs.append({"price": price, "win": int(oi == mk["win_idx"]), "ct": mk["ct"]})
        if i % 100 == 0:
            print(f"  ...{i} markets, {len(recs)} with pre-match price")
        time.sleep(0.04)
    report(recs, no_price, len(mkts))


def calib(rows):
    out = []
    for lo, hi in [(0.05, 0.25), (0.25, 0.40), (0.40, 0.50), (0.50, 0.60),
                   (0.60, 0.75), (0.75, 0.95)]:
        sub = [r for r in rows if lo <= r["price"] < hi]
        n = len(sub)
        if not n:
            out.append((lo, hi, 0, 0, 0, 0)); continue
        avg = st.mean(r["price"] for r in sub) * 100
        wr = 100 * sum(r["win"] for r in sub) / n
        out.append((lo, hi, n, avg, wr, wr - avg))
    return out


def report(recs, no_price, total):
    L = ["# Esports Market Efficiency Gate", ""]
    L.append(f"Resolved esports markets: {total}. With a tradeable pre-match price "
             f"({LEAD_H}h pre-close): {len(recs)}. No usable price (too thin): {no_price}.")
    L.append("")
    dated = sorted(recs, key=lambda r: r["ct"]); mid = len(dated) // 2
    for name, rows in [("ALL", recs), ("TRAIN (early)", dated[:mid]), ("TEST (late)", dated[mid:])]:
        L.append(f"## {name} (N={len(rows)})")
        L.append("| Price band | N | Avg price ¢ | Realized win% | Buy EV ¢ |")
        L.append("|------------|---|-------------|---------------|----------|")
        for lo, hi, n, avg, wr, ev in calib(rows):
            if not n:
                L.append(f"| {lo:.2f}-{hi:.2f} | 0 | - | - | - |"); continue
            L.append(f"| {lo:.2f}-{hi:.2f} | {n} | {avg:.0f} | {wr:.0f}% | {ev:+.1f} |")
        L.append("")
    L.append("## Read")
    L.append("Realized win% ~ price in BOTH train & test => efficient => a model can't "
             "beat it => stop. A band consistently off (e.g. favorites underpriced) in "
             "BOTH => exploitable => build the Elo/form model next. Also watch the "
             "liquidity line: if most markets have no tradeable pre-match price, the "
             "edge is academic (can't get filled).")
    out = r"C:\Reports\PurpleSalmon\esports-calibration-report.md"
    open(out, "w", encoding="utf-8").write("\n".join(L))
    print("\n".join(L).replace("¢", "c").replace("~", "~").replace("=>", "=>").encode("ascii", "replace").decode())
    print(f"\nWrote {out}")


if __name__ == "__main__":
    main()
