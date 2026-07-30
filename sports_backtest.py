"""Sports game-market efficiency backtest (the high-N pivot). READ-ONLY.

Kalshi MLB/NBA/NHL game-winner markets have real history + candles, so unlike CPI
we can actually calibration-test them. Question: are Kalshi sports prices efficient
(realized win% ~ price), or is there a retail mispricing (favorite-longshot, etc.)?

Pulls settled game markets + candles (public API, cached/resumable), then prices
each at a pre-game-ish point (~4h before close) and checks calibration + buy-favorite
EV after fees. Same method that found weather efficient.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import time
from collections import defaultdict

import requests

import big_backtest as bb

API = "https://api.elections.kalshi.com/trade-api/v2"
OUT = r"C:\Reports\PurpleSalmon\kalshi_history\sports"
SERIES = ["KXMLBGAME"]      # start with the highest-N market
MAX_MARKETS = 400           # cap per series for a fast first pass
PREGAME_H = 4               # hours before close ~ pre-game price
THROTTLE = 0.13

_s = requests.Session()
_s.headers["Accept"] = "application/json"


def _get(path, params=None, tries=4):
    for i in range(tries):
        r = _s.get(f"{API}{path}", params=params, timeout=30)
        if r.status_code == 429:
            time.sleep(1.3 * (i + 1))
            continue
        if r.status_code >= 400:
            return None
        time.sleep(THROTTLE)
        return r.json()
    return None


def _ts(s):
    try:
        return int(dt.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp())
    except (TypeError, ValueError, AttributeError):
        return None


def pull(series):
    d = os.path.join(OUT, series)
    os.makedirs(d, exist_ok=True)
    cursor, got = None, 0
    while got < MAX_MARKETS:
        params = {"series_ticker": series, "status": "settled", "limit": 200}
        if cursor:
            params["cursor"] = cursor
        data = _get("/markets", params)
        if not data:
            break
        for m in data.get("markets", []):
            if got >= MAX_MARKETS:
                break
            tk = m.get("ticker")
            cache = os.path.join(d, f"{tk}.json")
            got += 1
            if os.path.exists(cache):
                continue
            st, et = _ts(m.get("open_time")), _ts(m.get("close_time"))
            candles = []
            if st and et:
                cd = _get(f"/series/{series}/markets/{tk}/candlesticks",
                          {"start_ts": st, "end_ts": et, "period_interval": 60})
                candles = (cd or {}).get("candlesticks", []) if cd else []
            json.dump({"ticker": tk, "result": m.get("result"),
                       "open_time": m.get("open_time"), "close_time": m.get("close_time"),
                       "candles": candles},
                      open(cache, "w", encoding="utf-8"))
        cursor = data.get("cursor")
        if not cursor:
            break
    print(f"  {series}: cache has {len(os.listdir(d))} markets")


def analyze():
    rows = []
    for series in SERIES:
        d = os.path.join(OUT, series)
        if not os.path.isdir(d):
            continue
        for fn in os.listdir(d):
            m = json.load(open(os.path.join(d, fn), encoding="utf-8"))
            et = _ts(m.get("close_time"))
            res = m.get("result")
            if et is None or res not in ("yes", "no"):
                continue
            ask, bid = bb.ask_bid_at(m.get("candles") or [], et - PREGAME_H * 3600)
            if ask is None or not (0 < ask < 100):
                continue
            rows.append({"ask": ask, "bid": bid, "yes": res == "yes"})
    report(rows)


def report(rows):
    L = ["# Sports (MLB) Game-Market Efficiency", ""]
    L.append(f"Markets priced ~{PREGAME_H}h pre-close: {len(rows)}. "
             "Calibration: realized win% vs price. Fair market -> they match & "
             "buy-favorite EV ~ 0 after fees.")
    L.append("")
    L.append("| Price band ¢ | N | Avg price | Realized YES% | Buy-YES Net EV ¢ |")
    L.append("|--------------|---|-----------|---------------|------------------|")
    for lo, hi in [(1, 20), (21, 35), (36, 45), (46, 55), (56, 65), (66, 80), (81, 99)]:
        sub = [r for r in rows if lo <= r["ask"] <= hi]
        n = len(sub)
        if not n:
            L.append(f"| {lo}-{hi} | 0 | - | - | - |")
            continue
        avg = sum(r["ask"] for r in sub) / n
        win = 100 * sum(1 for r in sub if r["yes"]) / n
        ev = sum((100 if r["yes"] else 0) - r["ask"] - bb.fee_cents(r["ask"]) for r in sub) / n
        L.append(f"| {lo}-{hi} | {n} | {avg:.0f} | {win:.0f}% | {ev:+.1f} |")
    # overall favorite (>50c) buy EV
    fav = [r for r in rows if r["ask"] >= 50]
    if fav:
        ev = sum((100 if r["yes"] else 0) - r["ask"] - bb.fee_cents(r["ask"]) for r in fav) / len(fav)
        L.append("")
        L.append(f"Buy every favorite (ask≥50): N={len(fav)}, Net EV {ev:+.1f}¢/contract.")
    L.append("")
    out = r"C:\Reports\PurpleSalmon\sports-backtest-report.md"
    open(out, "w", encoding="utf-8").write("\n".join(L))
    print("\n".join(L).replace("¢", "c").replace("≥", ">=").replace("−", "-").encode("ascii", "replace").decode())
    print(f"\nWrote {out}")


if __name__ == "__main__":
    for sname in SERIES:
        pull(sname)
    analyze()
