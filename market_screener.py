"""Edge-likelihood market screener for Kalshi + Polymarket. READ-ONLY.

Does NOT claim to find edge — it ranks markets by the CONDITIONS under which edge is
plausible for a retail trader, per what this whole project taught us:
  - objectively resolvable (binary, clean settlement)
  - DUMB-MONEY pool (entertainment/novelty/pop-culture), NOT sharp/insider topics
    (politics, macro, crypto price, major-sports lines, geopolitics)
  - tradeable-but-inefficient spread (wide enough to matter, not a dead no-fill book)
  - volume sweet spot (enough flow to trade, not so much it's bot-saturated)

It outputs a ranked shortlist. You then apply YOUR domain knowledge + the validation
discipline (one-obs-per-event, out-of-sample, after costs) before risking anything.
"""

from __future__ import annotations

import csv
import json
import time

import requests

S = requests.Session(); S.headers["Accept"] = "application/json"
KALSHI = "https://api.elections.kalshi.com/trade-api/v2/markets"
GAMMA = "https://gamma-api.polymarket.com/markets"
OUT_MD = r"C:\Reports\PurpleSalmon\market-screen.md"
OUT_CSV = r"C:\Reports\PurpleSalmon\market-screen.csv"

DUMB = ["oscar", "emmy", "grammy", "golden globe", "box office", "rotten tomato",
        "spotify", "billboard", "album", "movie", "film", "netflix", "celebrity",
        "kardashian", "taylor swift", "time person", "award", "metacritic", "imdb",
        "wordle", "game award", "esports", "twitch", "youtube", "mrbeast", "tiktok",
        "reality", "bachelor", "survivor", "dancing with", "streaming", "song of",
        "artist of", "brand deal", "retire", "#1 song", "top artist", "league of legends"]
SHARP = ["president", "election", "senate", "house seat", "governor", "primary",
         "nominee", "republican", "democrat", "congress", "fed ", "fomc",
         "interest rate", "cpi", "inflation", "gdp", "jobless", "payroll", "recession",
         "bitcoin", "ethereum", "btc", "eth/", "solana", "exchange rate", " war",
         "strike on", "ceasefire", "missile", "nuclear", "treaty", "nfl", "nba", "mlb",
         " vs ", " vs.", "premier league", "champions league", "super bowl",
         "world cup", "rate decision", "tariff", "shutdown"]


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


def categorize(title: str) -> str:
    t = title.lower()
    if any(k in t for k in DUMB):
        return "dumb-money"
    if any(k in t for k in SHARP):
        return "sharp"
    return "neutral"


def score(spread, vol, cat, binary, vol_lo, vol_hi):
    s = 0.0
    # spread: tradeable-but-inefficient band
    if 3 <= spread <= 15:
        s += 2
    elif 16 <= spread <= 25:
        s += 1
    # volume sweet spot (per-venue bands)
    if vol_lo <= vol <= vol_hi:
        s += 2
    elif vol > vol_hi * 8:
        s -= 1  # likely sharp-saturated
    elif vol < vol_lo:
        s -= 1  # untradeable / no flow
    # category
    s += {"dumb-money": 3, "neutral": 0, "sharp": -3}[cat]
    if binary:
        s += 1
    return s


def pull_kalshi(maxn=6000):
    out, cursor = [], None
    while len(out) < maxn:
        p = {"status": "open", "limit": 1000}
        if cursor:
            p["cursor"] = cursor
        d = _get(KALSHI, p)
        if not d:
            break
        for m in d.get("markets", []):
            yb, ya = m.get("yes_bid"), m.get("yes_ask")
            if yb is None or ya is None or not (0 < ya < 100):
                continue  # skip parlay junk / unquoted
            spread = ya - yb
            vol = float(m.get("volume") or 0)
            title = m.get("title") or ""
            cat = categorize(title)
            out.append({"venue": "Kalshi", "title": title[:70], "spread": spread,
                        "vol": vol, "cat": cat,
                        "score": score(spread, vol, cat, True, 1000, 100000),
                        "ticker": m.get("ticker")})
        cursor = d.get("cursor")
        if not cursor:
            break
        time.sleep(0.05)
    return out


def pull_poly(maxn=4000):
    out, offset = [], 0
    while len(out) < maxn and offset < maxn + 2000:
        d = _get(GAMMA, {"closed": "false", "active": "true", "limit": 100,
                         "offset": offset, "order": "volume", "ascending": "false"})
        if not d:
            break
        for m in d:
            bb, ba = m.get("bestBid"), m.get("bestAsk")
            if bb is None or ba is None:
                continue
            spread = round((ba - bb) * 100)
            if not (0 < spread < 100):
                continue
            try:
                oc = json.loads(m.get("outcomes") or "[]")
            except (json.JSONDecodeError, TypeError):
                oc = []
            vol = float(m.get("volume") or 0)
            q = m.get("question") or ""
            cat = categorize(q)
            out.append({"venue": "Poly", "title": q[:70], "spread": spread,
                        "vol": vol, "cat": cat,
                        "score": score(spread, vol, cat, len(oc) == 2, 5000, 200000),
                        "ticker": m.get("slug")})
        offset += 100
        time.sleep(0.05)
    return out


def main():
    rows = pull_kalshi() + pull_poly()
    rows.sort(key=lambda r: (-r["score"], -r["vol"]))
    with open(OUT_CSV, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["venue", "score", "cat", "spread", "vol", "title", "ticker"])
        w.writeheader()
        for r in rows:
            w.writerow({k: r[k] for k in w.fieldnames})
    # markdown: top candidates (dumb-money, score>=4)
    top = [r for r in rows if r["score"] >= 4][:40]
    L = ["# Edge-Likelihood Market Screen", ""]
    L.append(f"Scanned {len(rows)} live 2-sided markets. Score rewards: dumb-money "
             "category, tradeable spread (3-15c), volume sweet-spot, binary. "
             "High score = CONDITIONS for edge, NOT proven edge — apply your domain "
             "knowledge + validate (one-obs/event, OOS, after costs).")
    L.append("")
    from collections import Counter
    c = Counter(r["cat"] for r in rows)
    L.append(f"Category mix: dumb-money={c['dumb-money']}, neutral={c['neutral']}, sharp={c['sharp']}")
    L.append("")
    L.append("## Top candidates (score >= 4)")
    L.append("| Venue | Score | Cat | Spread¢ | Volume | Market |")
    L.append("|-------|-------|-----|---------|--------|--------|")
    for r in top:
        L.append(f"| {r['venue']} | {r['score']:.0f} | {r['cat']} | {r['spread']:.0f} | "
                 f"{r['vol']:,.0f} | {r['title']} |")
    L.append("")
    L.append(f"Full ranked list ({len(rows)} markets) in market-screen.csv.")
    L.append("")
    L.append("## How to use this")
    L.append("1. Scan the top list for a market in a domain YOU know better than the crowd.")
    L.append("2. Pull its history (we have the pullers), test if your read beats the price "
             "out-of-sample, one obs per event, after fees/slippage.")
    L.append("3. Only the markets that pass THAT are real. The screen just narrows the hunt.")
    open(OUT_MD, "w", encoding="utf-8").write("\n".join(L))
    print("\n".join(L).replace("¢", "c").replace(">=", ">=").encode("ascii", "replace").decode())
    print(f"\nWrote {OUT_MD} and {OUT_CSV}")


if __name__ == "__main__":
    main()
