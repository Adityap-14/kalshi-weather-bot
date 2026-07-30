"""TSA-gate test: does KXTSAW price the already-published partial-week TSA data?

THE NICHE THESIS (MASTER-SUMMARY 'dumb-money information' angle): KXTSAW settles on
the WEEKLY AVERAGE of TSA daily checkpoint counts, and TSA publishes each day's count
the next morning (~9am ET). By Thursday 3/7 days are public, by Sunday 6/7 — the
answer is mostly KNOWN, not forecast. If the crowd doesn't consolidate the public
drip, the near-the-money thresholds misprice and a simple model prints. If the
regulars price it (like weather), all edges ~0 and the door closes.

METHOD ($0, read-only):
  - Scrape TSA daily counts (current + prior-year pages). Day D publishes D+1 14:00Z.
  - For each settled KXTSAW event (Mon-Sun week, '>X avg' threshold ladder):
    decisions THU/SAT/SUN 15:00Z. Model: known days + level-adjusted day-of-week
    forecast for the rest (DOW base = mean of last 4 same-DOW values pre-week,
    level = known-days vs their DOW bases). P(avg>X) via normal with sigma from the
    EXPANDING-WINDOW history of this exact predictor's errors (no lookahead).
  - Market side: real hourly-candle ask/bid at the decision ts (last candle ended
    <= ts), thresholds within 4 buckets of the model mean. One trade per event per
    decision: max |edge| >= EDGE_MIN, YES or NO. Kalshi fee ceil(7*p*(1-p)).
  - Report pooled + train/test by time, plus market calibration & model MAE.

Ledger: C:\\Reports\\PurpleSalmon\\tsa-gate-rows.jsonl (resume-safe)
Report: C:\\Reports\\PurpleSalmon\\tsa-gate-report.md
"""
from __future__ import annotations

import datetime as dt
import json
import math
import re
import statistics as st
import time

import requests

S = requests.Session()
S.headers["User-Agent"] = "Mozilla/5.0 (research; read-only)"
API = "https://api.elections.kalshi.com/trade-api/v2"
OUT = r"C:\Reports\PurpleSalmon\tsa-gate-report.md"
LEDGER = r"C:\Reports\PurpleSalmon\tsa-gate-rows.jsonl"
TSA_URL = "https://www.tsa.gov/travel/passenger-volumes"
PUBLISH_UTC_H = 14            # day D is public from D+1 14:00Z (~9-10am ET)
DECISIONS = [("THU", 3), ("SAT", 5), ("SUN", 6)]   # name, days known if on-time
DECISION_UTC_H = 15
EDGE_MIN = 10.0
NEAR_BUCKETS = 4
MIN_SIGMA_WEEKS = 8
ROW_RE = re.compile(r"<tr[^>]*>\s*<td[^>]*>\s*(\d{1,2}/\d{1,2}/\d{4})\s*</td>\s*"
                    r"<td[^>]*>\s*([\d,]+)\s*</td>", re.S)


def fetch_tsa_days():
    """{date: count} from the current page + prior-year pages."""
    days = {}
    for suffix in ("", "/2025", "/2024"):
        try:
            r = S.get(TSA_URL + suffix, timeout=60)
        except requests.RequestException:
            continue
        if r.status_code != 200:
            continue
        for ds, vs in ROW_RE.findall(r.text):
            try:
                d = dt.datetime.strptime(ds, "%m/%d/%Y").date()
                days[d] = int(vs.replace(",", ""))
            except ValueError:
                pass
        time.sleep(0.3)
    return days


def kalshi_events():
    evs, cursor = [], None
    while True:
        params = {"series_ticker": "KXTSAW", "status": "settled", "limit": 200,
                  "with_nested_markets": "true"}
        if cursor:
            params["cursor"] = cursor
        r = S.get(f"{API}/events", params=params, timeout=30)
        if r.status_code != 200:
            break
        d = r.json()
        evs += d.get("events", [])
        cursor = d.get("cursor")
        if not cursor or not d.get("events"):
            break
        time.sleep(0.2)
    return evs


def week_of(event_ticker):
    """KXTSAW-26JUN07 -> (monday, sunday) dates."""
    tail = event_ticker.split("-")[-1]
    try:
        end = dt.datetime.strptime(tail, "%y%b%d").date()
    except ValueError:
        return None, None
    return end - dt.timedelta(days=6), end


def candles(ticker, st_ts, et_ts):
    try:
        r = S.get(f"{API}/series/KXTSAW/markets/{ticker}/candlesticks",
                  params={"start_ts": st_ts, "end_ts": et_ts, "period_interval": 60},
                  timeout=30)
        return r.json().get("candlesticks", []) if r.status_code == 200 else []
    except requests.RequestException:
        return []


def cents(c, side):
    v = c.get(side) or {}
    if not isinstance(v, dict):
        return None
    cd = v.get("close_dollars")
    if cd is not None:
        try:
            return round(float(cd) * 100)
        except (TypeError, ValueError):
            return None
    return v.get("close")


def quote_at(cs, ts):
    ch = None
    for c in sorted(cs, key=lambda x: x.get("end_period_ts", 0)):
        if c.get("end_period_ts", 0) <= ts:
            ch = c
        else:
            break
    return (cents(ch, "yes_ask"), cents(ch, "yes_bid")) if ch else (None, None)


def fee(p):
    return math.ceil(7 * (p / 100) * (1 - p / 100))


def known_days(days, monday, ts):
    """Week days whose value was PUBLIC at ts (D+1 14:00Z rule)."""
    out = {}
    for i in range(7):
        d = monday + dt.timedelta(days=i)
        pub = dt.datetime(d.year, d.month, d.day, PUBLISH_UTC_H,
                          tzinfo=dt.timezone.utc) + dt.timedelta(days=1)
        if d in days and pub.timestamp() <= ts:
            out[d] = days[d]
    return out


def dow_base(days, monday, d):
    """Mean of the last 4 same-weekday values strictly before the week."""
    vals, cur = [], d - dt.timedelta(days=7)
    while len(vals) < 4 and cur > monday - dt.timedelta(days=42):
        if cur < monday and cur in days:
            vals.append(days[cur])
        cur -= dt.timedelta(days=7)
    return st.mean(vals) if vals else None


def predict_avg(days, monday, ts):
    """Level-adjusted DOW model -> predicted weekly average, n_known."""
    kn = known_days(days, monday, ts)
    full = [monday + dt.timedelta(days=i) for i in range(7)]
    bases = {d: dow_base(days, monday, d) for d in full}
    if any(bases[d] is None for d in full):
        return None, len(kn)
    if kn:
        level = sum(kn.values()) / sum(bases[d] for d in kn)
    else:
        level = 1.0
    total = sum(kn.values()) + sum(bases[d] * level for d in full if d not in kn)
    return total / 7, len(kn)


def sigma_history(days, weeks, dec_name):
    """{sunday: pred_error} of this predictor for every fully-known week."""
    errs = {}
    dec_dow = {"THU": 3, "SAT": 5, "SUN": 6}[dec_name]
    for monday, sunday in weeks:
        if any((monday + dt.timedelta(days=i)) not in days for i in range(7)):
            continue
        ts = dt.datetime(monday.year, monday.month, monday.day, DECISION_UTC_H,
                         tzinfo=dt.timezone.utc) + dt.timedelta(days=dec_dow)
        pred, _ = predict_avg(days, monday, ts.timestamp())
        if pred is None:
            continue
        actual = st.mean(days[monday + dt.timedelta(days=i)] for i in range(7))
        errs[sunday] = actual - pred
    return errs


def done_keys():
    done = set()
    try:
        for ln in open(LEDGER, encoding="utf-8"):
            try:
                r = json.loads(ln)
                done.add((r["event"], r["decision"]))
            except (json.JSONDecodeError, KeyError):
                pass
    except OSError:
        pass
    return done


def main():
    days = fetch_tsa_days()
    print(f"[tsa] {len(days)} daily counts "
          f"({min(days)} .. {max(days)})" if days else "[tsa] NO DATA", flush=True)
    if not days:
        return
    evs = kalshi_events()
    print(f"[kalshi] {len(evs)} settled KXTSAW events", flush=True)
    # all market weeks, oldest first, for expanding-window sigma
    wk = {week_of(e["event_ticker"]) for e in evs} | {
        (s - dt.timedelta(days=6), s) for s in
        [min(days) + dt.timedelta(days=(6 - min(days).weekday()) % 7 + 7 * k)
         for k in range(0, (max(days) - min(days)).days // 7)]
    }
    weeks = sorted((m, s) for m, s in wk if m and s)
    err_hist = {name: sigma_history(days, weeks, name) for name, _ in DECISIONS}
    done = done_keys()
    rows = []
    for e in sorted(evs, key=lambda x: x["event_ticker"]):
        et = e["event_ticker"]
        monday, sunday = week_of(et)
        if not monday:
            continue
        actual_days = [days.get(monday + dt.timedelta(days=i)) for i in range(7)]
        actual = st.mean(v for v in actual_days) if all(actual_days) else None
        mkts = [m for m in e.get("markets", []) if m.get("strike_type") == "greater"
                and m.get("floor_strike") is not None and m.get("result") in ("yes", "no")]
        if len(mkts) < 5:
            continue
        mkts.sort(key=lambda m: m["floor_strike"])
        step = mkts[1]["floor_strike"] - mkts[0]["floor_strike"]
        cseries = {}
        for dec_name, _nk in DECISIONS:
            if (et, dec_name) in done:
                continue
            dec_dow = {"THU": 3, "SAT": 5, "SUN": 6}[dec_name]
            ts = int((dt.datetime(monday.year, monday.month, monday.day,
                                  DECISION_UTC_H, tzinfo=dt.timezone.utc)
                      + dt.timedelta(days=dec_dow)).timestamp())
            pred, nk = predict_avg(days, monday, ts)
            if pred is None:
                continue
            errs = [v for s, v in err_hist[dec_name].items() if s < monday]
            if len(errs) < MIN_SIGMA_WEEKS:
                continue
            sig = st.pstdev(errs) or 1.0
            near = [m for m in mkts
                    if abs(m["floor_strike"] - pred) <= NEAR_BUCKETS * step]
            best = None
            for m in near:
                if m["ticker"] not in cseries:
                    cseries[m["ticker"]] = candles(m["ticker"], ts - 7 * 86400,
                                                   ts + 3600)
                    time.sleep(0.12)
                ask, bid = quote_at(cseries[m["ticker"]], ts)
                p_yes = 100 * (1 - 0.5 * (1 + math.erf(
                    (m["floor_strike"] - pred) / (sig * math.sqrt(2)))))
                won_yes = m["result"] == "yes"
                if ask is not None and 0 < ask < 100:
                    edge = p_yes - ask
                    if best is None or edge > best["edge"]:
                        best = {"side": "yes", "edge": edge, "price": ask,
                                "won": won_yes, "m": m, "p": p_yes}
                if bid is not None and 0 < bid < 100:
                    no_price = 100 - bid
                    edge = (100 - p_yes) - no_price
                    if best is None or edge > best["edge"]:
                        best = {"side": "no", "edge": edge, "price": no_price,
                                "won": not won_yes, "m": m, "p": p_yes}
            if best is None:
                continue
            traded = best["edge"] >= EDGE_MIN
            net = (((100 - best["price"]) - fee(best["price"])) if best["won"]
                   else -best["price"]) if traded else None
            rec = {"event": et, "decision": dec_name, "week_end": sunday.isoformat(),
                   "n_known": nk, "pred": round(pred), "sigma": round(sig),
                   "actual": round(actual) if actual else None,
                   "threshold": best["m"]["floor_strike"], "side": best["side"],
                   "model_p": round(best["p"], 1), "price": best["price"],
                   "edge": round(best["edge"], 1), "traded": traded,
                   "won": best["won"] if traded else None, "net": net}
            rows.append(rec)
            with open(LEDGER, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec) + "\n")
            print(f"  {et} {dec_name}: known {nk}/7 pred {pred:,.0f}±{sig:,.0f} "
                  f"-> {best['side'].upper()} >{best['m']['floor_strike']:,} "
                  f"@{best['price']}c edge {best['edge']:+.0f} "
                  f"{'TRADE' if traded else 'pass'}", flush=True)
    allrows = []
    try:
        for ln in open(LEDGER, encoding="utf-8"):
            try:
                allrows.append(json.loads(ln))
            except json.JSONDecodeError:
                pass
    except OSError:
        allrows = rows
    report(allrows, days)


def _block(rows):
    t = [r for r in rows if r["traded"]]
    if not t:
        return None
    w = sum(1 for r in t if r["won"])
    ev = st.mean(r["net"] for r in t)
    n = len(t)
    se = (st.pstdev([r["net"] for r in t]) / math.sqrt(n)) if n > 1 else 0
    return n, 100 * w / n, st.mean(r["price"] for r in t), ev, (ev / se if se else 0), \
        sum(r["net"] for r in t) / 100


def report(rows, days):
    rows.sort(key=lambda r: r["week_end"])
    L = ["# TSA-Gate Test — does KXTSAW price the public partial-week data?", "",
         f"Generated {dt.datetime.now().isoformat(timespec='seconds')}  ·  "
         f"events x decisions: {len(rows)}  ·  edge gate {EDGE_MIN:.0f}pts  ·  "
         f"one trade max per event-decision", "",
         "Model = published days + level-adjusted day-of-week forecast; sigma from "
         "expanding-window history of the predictor's own errors (no lookahead). "
         "Trade only when |model − market| >= gate, at real hourly-candle quotes.", ""]
    mae = [abs(r["pred"] - r["actual"]) for r in rows
           if r["actual"] and r["decision"] == "SUN"]
    if mae:
        L.append(f"Model MAE at SUN (6/7 days known): {st.mean(mae):,.0f} "
                 f"on the weekly average (bucket step is 50,000).")
        L.append("")
    for dec_name, nk in DECISIONS:
        rs = [r for r in rows if r["decision"] == dec_name]
        if not rs:
            continue
        mid = len(rs) // 2
        L += [f"## {dec_name} decision (~{nk}/7 days public)  ·  "
              f"{len(rs)} events, {sum(1 for r in rs if r['traded'])} trades", "",
              "| Set | Trades | Win% | Avg price¢ | EV¢ | t | Tot$ |",
              "|-----|--------|------|-----------|-----|---|------|"]
        for sname, sub in [("ALL", rs), ("TRAIN", rs[:mid]), ("TEST", rs[mid:])]:
            b = _block(sub)
            if b:
                n, w, ap, ev, tstat, tot = b
                L.append(f"| {sname} | {n} | {w:.0f}% | {ap:.0f} | {ev:+.1f} | "
                         f"{tstat:.1f} | {tot:+.2f} |")
        L.append("")
    L += ["## Per-event trades", "",
          "| Week end | Dec | Known | Pred | Actual | Trade | Price¢ | Edge | Result | Net¢ |",
          "|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        if r["traded"]:
            L.append(f"| {r['week_end']} | {r['decision']} | {r['n_known']}/7 | "
                     f"{r['pred']:,} | {r['actual'] or '?':,} | "
                     f"{r['side'].upper()} >{r['threshold']:,} | {r['price']} | "
                     f"{r['edge']:+.0f} | "
                     f"{'WIN' if r['won'] else 'loss'} | {r['net']:+} |")
    L += ["", "## Read",
          "EV clearly positive in TRAIN AND TEST at the SAME decision => the drip is "
          "unpriced => first real information edge, weekly recurrence. EV ~0 or "
          "sign-flipping => the regulars price the public data (same as weather) => "
          "door closed, file the tooling."]
    open(OUT, "w", encoding="utf-8").write("\n".join(L) + "\n")
    print(f"\n[tsa-gate] wrote {OUT} ({len(rows)} rows)")


if __name__ == "__main__":
    main()
