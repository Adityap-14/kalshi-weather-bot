"""WU-bias directional test (PM-internal, $0, read-only).

HYPOTHESIS (from basis_risk_test): PM weather settles on Wunderground's METAR-based
daily max, which misses between-METAR peaks and reads ~1F LOWER than the NWS CLI max
~19% of days. If PM's crowd prices off NWS forecasts / Kalshi (which predict the CLI
max), then PM buckets BELOW the consensus favorite are systematically underpriced and
buckets above are overpriced. If PM's MMs already price the bias, everything is fair.

METHOD: for each resolved same-station PM event (9 cities x ~6 weeks):
  - reconstruct each bucket's YES price at DECISION_UTC_H from data-api trades
    (last trade <= decision ts; NO-side trades converted 1-price),
  - favorite = highest reconstructed price (require >= 25c),
  - strategies: buy favorite / fav-1 (one bucket lower) / fav+1 (one higher) at that
    price (+1c slippage), settle via outcomePrices,
  - report win% vs avg price and EV per strategy, pooled + TRAIN/TEST date split,
  - plus overall calibration by price band.

READ: fav-1 clearly +EV while fav+1 clearly -EV (train AND test) => the WU bias is
unpriced => first real directional edge, tradeable on PM. All ~fair => the bias is
priced (the MM knows) => dead, move on.

Output: C:\\Reports\\PurpleSalmon\\wu-bias-report.md
"""
from __future__ import annotations

import datetime as dt
import json
import re
import time

import requests

S = requests.Session()
S.headers["Accept"] = "application/json"

OUT = r"C:\Reports\PurpleSalmon\wu-bias-report.md"
TRADES = "https://data-api.polymarket.com/trades"
CITIES = ["seattle", "chicago", "atlanta", "nyc", "miami", "austin",
          "houston", "los-angeles", "san-francisco"]
MONTH_NAMES = ["january", "february", "march", "april", "may", "june", "july",
               "august", "september", "october", "november", "december"]
DECISION_UTC_H = 15          # ~11am ET / 8am PT: forecast-driven hour, pre-peak
MIN_FAV_CENTS = 25
SLIP_C = 1.0
B_RE = re.compile(r"between (\d+)\s*-\s*(\d+)", re.I)


def _get(url, params, tries=4):
    for i in range(tries):
        try:
            r = S.get(url, params=params, timeout=25)
        except requests.RequestException:
            time.sleep(1.5 * (i + 1)); continue
        if r.status_code == 429 or r.status_code >= 500:
            time.sleep(1.5 * (i + 1)); continue
        if r.status_code >= 400:
            return None
        try:
            return r.json()
        except Exception:        # oversized/garbled payload (seen: MemoryError) — skip
            return None
    return None


def pm_event(slug):
    d = _get("https://gamma-api.polymarket.com/events", {"slug": slug})
    return d[0] if d else None


def yes_price_at(cond, ts):
    """Reconstruct YES price (cents) from the last trade <= ts."""
    trades = _get(TRADES, {"market": cond, "limit": 500})
    if not isinstance(trades, list) or not trades:
        return None
    best_t, best_p = None, None
    for t in trades:
        tts = t.get("timestamp") or 0
        if tts > ts:
            continue
        price = float(t.get("price") or 0)
        oi = t.get("outcomeIndex")
        if oi is None or not (0 < price < 1):
            continue
        yp = price if int(oi) == 0 else 1.0 - price
        if best_t is None or tts > best_t:
            best_t, best_p = tts, yp * 100
    return best_p


LEDGER = r"C:\Reports\PurpleSalmon\wu-bias-rows.jsonl"


def _done():
    done = set()
    try:
        for ln in open(LEDGER, encoding="utf-8"):
            try:
                r = json.loads(ln)
                done.add((r["city"], r["date"]))
            except (json.JSONDecodeError, KeyError):
                pass
    except OSError:
        pass
    return done


def main():
    rows = []
    done = _done()
    if done:
        print(f"[resume] {len(done)} city-dates already logged, skipping", flush=True)
    today = dt.date.today()
    dates = [today - dt.timedelta(days=i) for i in range(2, 45)]
    for cs in CITIES:
        for d in dates:
            if (cs, d.isoformat()) in done:
                continue
            slug = f"highest-temperature-in-{cs}-on-{MONTH_NAMES[d.month - 1]}-{d.day}-{d.year}"
            e = pm_event(slug)
            time.sleep(0.1)
            if not e or not e.get("closed"):
                continue
            # 'between' buckets only, sorted by floor
            buckets = []
            for m in e.get("markets", []):
                b = B_RE.search(m.get("question") or "")
                if not b:
                    continue
                try:
                    prices = json.loads(m.get("outcomePrices") or "[]")
                    won = len(prices) == 2 and float(prices[0]) > 0.99
                except (json.JSONDecodeError, TypeError):
                    continue
                buckets.append({"lo": int(b.group(1)), "hi": int(b.group(2)),
                                "cond": m.get("conditionId"), "won": won})
            if len(buckets) < 3:
                continue
            buckets.sort(key=lambda x: x["lo"])
            # decision ts = DECISION_UTC_H on the event date
            ts = int(dt.datetime(d.year, d.month, d.day, DECISION_UTC_H,
                                 tzinfo=dt.timezone.utc).timestamp())
            for b in buckets:
                b["p"] = yes_price_at(b["cond"], ts)
                time.sleep(0.08)
            priced = [b for b in buckets if b["p"] is not None]
            if not priced:
                continue
            fav = max(priced, key=lambda x: x["p"])
            if fav["p"] < MIN_FAV_CENTS:
                continue
            fi = buckets.index(fav)
            legs = {"fav": fav,
                    "fav_minus1": buckets[fi - 1] if fi >= 1 else None,
                    "fav_plus1": buckets[fi + 1] if fi + 1 < len(buckets) else None}
            rec = {"city": cs, "date": d.isoformat()}
            for name, leg in legs.items():
                if leg is None or leg.get("p") is None:
                    continue
                p = leg["p"] + SLIP_C
                rec[name] = {"price": round(p, 1), "won": leg["won"],
                             "ev": round((100 - p) if leg["won"] else -p, 1)}
            rows.append(rec)
            with open(LEDGER, "a", encoding="utf-8") as fh:   # stream: crash-safe
                fh.write(json.dumps(rec) + "\n")
            print(f"  {cs} {d}: fav {fav['lo']}-{fav['hi']}@{fav['p']:.0f} "
                  + " ".join(f"{k}:{'W' if rec[k]['won'] else 'L'}@{rec[k]['price']}"
                             for k in ("fav", "fav_minus1", "fav_plus1") if k in rec),
                  flush=True)
    # report over EVERYTHING in the ledger (this run + prior runs)
    allrows = []
    try:
        for ln in open(LEDGER, encoding="utf-8"):
            try:
                allrows.append(json.loads(ln))
            except json.JSONDecodeError:
                pass
    except OSError:
        allrows = rows
    report(allrows)


def stat(rows, key):
    rs = [r[key] for r in rows if key in r]
    n = len(rs)
    if not n:
        return None
    w = sum(1 for x in rs if x["won"])
    return (n, 100 * w / n, sum(x["price"] for x in rs) / n,
            sum(x["ev"] for x in rs) / n, sum(x["ev"] for x in rs) / 100)


def report(rows):
    rows.sort(key=lambda r: r["date"])
    mid = len(rows) // 2
    sets = [("ALL", rows), ("TRAIN", rows[:mid]), ("TEST", rows[mid:])]
    L = ["# WU-Bias Directional Test (PM-internal)", "",
         f"Generated {dt.datetime.now().isoformat(timespec='seconds')}  ·  "
         f"events: {len(rows)}  ·  decision {DECISION_UTC_H}:00 UTC  ·  slip {SLIP_C}c", "",
         "PM settles on Wunderground (METAR max, ~1F low vs NWS CLI ~19% of days). If the "
         "crowd prices the CLI max, fav-1 should be +EV and fav+1 -EV. If MMs price the "
         "bias, all ~fair.", ""]
    for sname, rs in sets:
        L += [f"## {sname} (n events {len(rs)})", "",
              "| Strategy | n | Win% | Avg price¢ | EV¢ | Tot$ |",
              "|----------|---|------|-----------|-----|------|"]
        for key in ("fav", "fav_minus1", "fav_plus1"):
            s = stat(rs, key)
            if s:
                n, w, ap, ev, tot = s
                L.append(f"| {key} | {n} | {w:.0f}% | {ap:.0f} | {ev:+.1f} | {tot:+.2f} |")
        L.append("")
    # calibration by price band (all legs pooled)
    legs = [r[k] for r in rows for k in ("fav", "fav_minus1", "fav_plus1") if k in r]
    L += ["## Calibration (all sampled buckets, price band vs realized win%)", "",
          "| Band¢ | n | Win% | Avg price¢ | edge pts |", "|---|---|---|---|---|"]
    for lo, hi in [(0, 15), (15, 30), (30, 50), (50, 70), (70, 101)]:
        b = [x for x in legs if lo <= x["price"] < hi]
        if b:
            w = 100 * sum(1 for x in b if x["won"]) / len(b)
            ap = sum(x["price"] for x in b) / len(b)
            L.append(f"| {lo}-{hi} | {len(b)} | {w:.0f}% | {ap:.0f} | {w - ap:+.0f} |")
    L += ["", "## Read",
          "fav_minus1 clearly +EV AND fav_plus1 clearly -EV in BOTH train and test => the "
          "WU settlement bias is unpriced on PM => a real directional edge (size via the "
          "thin books, AVOID NYC/LA which have wilder source gaps). Everything ~fair => "
          "the bias is priced; close this thread."]
    open(OUT, "w", encoding="utf-8").write("\n".join(L) + "\n")
    print(f"\n[wu-bias] wrote {OUT}  ({len(rows)} events)")


if __name__ == "__main__":
    main()
