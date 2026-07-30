"""Find WINNING wallets on Polymarket daily weather (city-high-temp) markets, then
ask the only question that matters: is their winning real skill or just buying
near-certain favorites -- and would copying them survive slippage out-of-sample?

READ-ONLY. Polymarket trades are on-chain (data-api), so unlike Kalshi we CAN
attribute trades to wallets. Method:
  1. Pull resolved weather markets (keyword filter), get winner via outcomePrices~1.
  2. Per market pull trades; treat each BUY as held-to-resolution (weather settles same day).
  3. Per wallet: PnL, win rate, entry-band split (favorite >=0.85 = certainty premium,
     NOT edge; informed 0.35-0.75 = the only band that can be real).
  4. TRAIN/TEST split by date: do top-train wallets stay top in TEST? (skill vs luck)

Output: C:\\Reports\\PurpleSalmon\\weather-wallet-skill.md
"""
from __future__ import annotations
import json, time, statistics as st
from collections import defaultdict
import requests

GAMMA = "https://gamma-api.polymarket.com/markets"
TRADES = "https://data-api.polymarket.com/trades"
S = requests.Session(); S.headers["Accept"] = "application/json"
OUT = r"C:\Reports\PurpleSalmon\weather-wallet-skill.md"

KW = ("highest temperature", "high temp", "temperature in", "warmest", "coldest",
      "rainfall", "snow", "hurricane", "°c", "°f", "degrees")
NOISE = ("up-or-down", "hourly")
VOL_FLOOR = 2000.0
MAX_MARKETS = 280
MIN_MARKETS_PER_WALLET = 6     # need enough markets to separate skill from luck
INFORMED_LO, INFORMED_HI = 0.35, 0.75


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


def weather_markets():
    out, offset, scanned = [], 0, 0
    while offset < 16000 and len(out) < MAX_MARKETS:
        d = _get(GAMMA, {"closed": "true", "limit": 100, "offset": offset,
                         "order": "volume", "ascending": "false"})
        if not d:
            break
        for m in d:
            scanned += 1
            q = ((m.get("question") or "") + " " + (m.get("slug") or "")).lower()
            if not any(k in q for k in KW) or any(n in q for n in NOISE):
                continue
            if float(m.get("volume") or 0) < VOL_FLOOR:
                continue
            try:
                prices = json.loads(m.get("outcomePrices") or "[]")
            except (json.JSONDecodeError, TypeError):
                continue
            if len(prices) != 2 or max(float(prices[0]), float(prices[1])) < 0.99:
                continue
            out.append({"cond": m.get("conditionId"),
                        "win_idx": 0 if float(prices[0]) > 0.5 else 1,
                        "closed": (m.get("closedTime") or m.get("endDate") or "")[:10]})
        offset += 100; time.sleep(0.05)
    print(f"scanned {scanned}; resolved weather markets kept: {len(out)}", flush=True)
    return out


def collect(mkts):
    # wallet -> list of (price, win, notional, date)
    wal = defaultdict(list)
    for i, mk in enumerate(mkts):
        trades = _get(TRADES, {"market": mk["cond"], "limit": 1000})
        if isinstance(trades, list):
            for t in trades:
                if t.get("side") != "BUY":
                    continue
                oi = t.get("outcomeIndex")
                if oi is None:
                    continue
                price = float(t.get("price") or 0); size = float(t.get("size") or 0)
                if not (0 < price < 1) or size <= 0:
                    continue
                w = (t.get("proxyWallet") or t.get("maker") or t.get("taker") or "?").lower()
                wal[w].append((price, int(oi) == mk["win_idx"], size * price, mk["closed"]))
        if i % 50 == 0:
            print(f"  ...{i}/{len(mkts)} markets, {len(wal)} wallets", flush=True)
        time.sleep(0.04)
    return wal


def pnl(rows):                      # held-to-resolution PnL in dollars
    return sum(n * ((1.0 if win else 0.0) - p) / p for p, win, n, _ in rows)


def summarize(rows):
    n = len(rows)
    wins = sum(1 for _, win, _, _ in rows if win)
    avg_entry = st.mean(p for p, _, _, _ in rows)
    return n, 100 * wins / n, avg_entry, pnl(rows)


def report(wal):
    qualified = {w: r for w, r in wal.items()
                 if len({x[3] for x in r}) >= MIN_MARKETS_PER_WALLET}
    L = ["# Polymarket Weather — Wallet Skill Scan", "",
         f"Wallets trading >= {MIN_MARKETS_PER_WALLET} distinct resolved weather markets: "
         f"{len(qualified)} (of {len(wal)} total).", "",
         "PnL = held-to-resolution, in $ per $1 staked summed over BUYs. The favorite "
         "split is the key tell: winning by buying >=0.85 is the certainty premium, NOT "
         "copyable edge.", "",
         "## Top wallets by total PnL", "",
         "| Wallet | Mkts | Trades | Win% | AvgEntry | PnL$ | Informed-band PnL$ (0.35-0.75) |",
         "|--------|------|--------|------|----------|------|-------------------------------|"]
    ranked = sorted(qualified.items(), key=lambda kv: -pnl(kv[1]))
    for w, rows in ranked[:15]:
        n, wr, ae, pl_ = summarize(rows)
        inf = [x for x in rows if INFORMED_LO <= x[0] <= INFORMED_HI]
        ipl = pnl(inf)
        mk = len({x[3] for x in rows})
        L.append(f"| {w[:10]}… | {mk} | {n} | {wr:.0f}% | {ae:.2f} | {pl_:+.0f} | "
                 f"{ipl:+.0f} (n{len(inf)}) |")

    # skill vs luck: TRAIN/TEST split by date
    alldates = sorted({x[3] for r in qualified.values() for x in r if x[3]})
    L.append("")
    if len(alldates) >= 4:
        cut = alldates[len(alldates) // 2]
        L.append(f"## Persistence: top-5 TRAIN wallets (dates < {cut}) — do they win in TEST?")
        L.append("| Wallet | TRAIN PnL$ | TRAIN win% | TEST PnL$ | TEST win% |")
        L.append("|--------|-----------|-----------|----------|----------|")
        tr = {w: [x for x in r if x[3] < cut] for w, r in qualified.items()}
        te = {w: [x for x in r if x[3] >= cut] for w, r in qualified.items()}
        top_tr = sorted((w for w in qualified if len(tr[w]) >= 4),
                        key=lambda w: -pnl(tr[w]))[:5]
        for w in top_tr:
            tn, twr, _, tpl = summarize(tr[w])
            if te[w]:
                en, ewr, _, epl = summarize(te[w])
                L.append(f"| {w[:10]}… | {tpl:+.0f} | {twr:.0f}% | {epl:+.0f} | {ewr:.0f}% |")
            else:
                L.append(f"| {w[:10]}… | {tpl:+.0f} | {twr:.0f}% | (no test trades) | — |")
        L.append("")
        L.append("**Read:** real skill => TRAIN winners stay positive in TEST. If TEST PnL "
                 "flips negative or rides one favorite, it's the same selection mirage we've "
                 "killed on Kalshi and general Polymarket whale-copy.")
    open(OUT, "w", encoding="utf-8").write("\n".join(L))
    print("\n".join(L).encode("ascii", "replace").decode())
    print(f"\nWrote {OUT}", flush=True)


if __name__ == "__main__":
    report(collect(weather_markets()))
