"""ML feasibility probe — can ASOS-trajectory features + ML predict box outcomes
better than the MARKET PRICE already does?  READ-ONLY.

Construction (one row per cached city-day event):
  - decision time T = close_ts - LEAD_H hours (late afternoon).
  - walk 1-min ASOS obs UP TO T (no hindsight) -> trajectory features.
  - signal bucket = the between-bucket containing the ASOS running-max at T
    (the bucket our signal would actually buy).
  - benchmark predictor = that bucket's real Kalshi ask at T, as implied P(win).
  - label = did that bucket settle YES.

Then time-split (train = earlier dates, test = later dates, no leakage) and compare,
on the held-out test set, three predictors against the market:
  - MARKET   : ask/100                      (the price)
  - Model A  : ML on ASOS features ONLY     (does weather data beat the price?)
  - Model B  : ML on ASOS features + ask     (does ASOS add anything ON TOP of price?)
Metrics: Brier (lower=better) and ROC-AUC (higher=better).

Verdict: if MARKET's Brier <= Model A and Model B ~= MARKET, ASOS/ML is dominated
(no edge in public data). If a model beats MARKET out-of-sample, that's the first
real signal — worth a real-time feed.

Report: C:\\Reports\\PurpleSalmon\\ml-probe-report.md
ASOS disk cache: C:\\Reports\\PurpleSalmon\\asos_cache\\  (so reruns are cheap)
"""
from __future__ import annotations
import sys, glob, json, re, datetime as dt
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler
from sklearn.pipeline import make_pipeline
from sklearn.metrics import brier_score_loss, roc_auc_score

import big_backtest as bb
import latency_test as lt

CACHE = r"C:\Reports\PurpleSalmon\kalshi_history"
ASOS_CACHE = Path(r"C:\Reports\PurpleSalmon\asos_cache")
REPORT = Path(r"C:\Reports\PurpleSalmon\ml-probe-report.md")
DATE_LO = "2026-04-20"     # bound the ASOS pulls to a tractable recent window
# decision time = close - LEAD_H. These markets stay open overnight AFTER the high
# is set, so close-4h is post-resolution (winner=100c, losers~1c = degenerate).
# 12h pre-close lands ~midday local, when the high is still uncertain and the
# favorite trades at real odds (same point stop_sweep uses).
LEAD_H = 12
TEST_FRAC = 0.30           # last 30% of distinct dates = out-of-sample

ASOS_CACHE.mkdir(parents=True, exist_ok=True)

FEATS_ASOS = ["running_max_f", "current_f", "drop_f", "mins_since_peak",
              "slope_30", "slope_60", "hour_utc", "n_obs",
              "bucket_mid", "gap_mid_rm", "gap_mid_cur", "rm_minus_floor", "cap_minus_rm"]


def date_from_ticker(tk: str) -> str | None:
    m = re.search(r"-(\d{2})([A-Z]{3})(\d{2})", tk or "")
    if not m:
        return None
    mo = {"JAN":1,"FEB":2,"MAR":3,"APR":4,"MAY":5,"JUN":6,"JUL":7,"AUG":8,
          "SEP":9,"OCT":10,"NOV":11,"DEC":12}.get(m.group(2))
    if not mo:
        return None
    return f"20{m.group(1)}-{mo:02d}-{int(m.group(3)):02d}"


def obs_for(sid: str, day_s: str) -> list:
    """1-min ASOS (t, tempF), disk-cached so reruns don't re-hit the network."""
    cp = ASOS_CACHE / f"{sid}_{day_s}.json"
    if cp.exists():
        try:
            return [tuple(x) for x in json.loads(cp.read_text())]
        except (json.JSONDecodeError, OSError):
            pass
    try:
        obs = sorted(lt.pull_1min_obs(sid, day_s))
    except Exception:
        obs = []
    try:
        cp.write_text(json.dumps(obs))
    except OSError:
        pass
    return obs


def temp_at_or_before(obs: list, t: int):
    v = None
    for ot, tf in obs:
        if ot <= t:
            v = tf
        else:
            break
    return v


def features_at(obs: list, t: int) -> dict | None:
    upto = [(ot, tf) for ot, tf in obs if ot <= t]
    if len(upto) < 60:
        return None
    rm = -999.0; rmt = None
    for ot, tf in upto:
        if tf > rm:
            rm = tf; rmt = ot
    cur = upto[-1][1]
    t30 = temp_at_or_before(upto, t - 1800)
    t60 = temp_at_or_before(upto, t - 3600)
    return {
        "running_max_f": rm,
        "current_f": cur,
        "drop_f": rm - cur,
        "mins_since_peak": (t - rmt) / 60.0 if rmt else 0.0,
        "slope_30": (cur - t30) if t30 is not None else 0.0,
        "slope_60": (cur - t60) if t60 is not None else 0.0,
        "hour_utc": dt.datetime.fromtimestamp(t, dt.timezone.utc).hour,
        "n_obs": len(upto),
        "_rm": rm,
    }


def build_rows() -> list:
    sids = lt.station_ids()
    today = dt.date.today().isoformat()
    rows = []
    files = sorted(glob.glob(CACHE + r"\*\*.json"))
    for f in files:
        try:
            ev = json.load(open(f, encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        city = ev.get("city")
        ms = [m for m in ev.get("markets", [])
              if m.get("strike_type") == "between" and m.get("floor_strike") is not None]
        if not ms:
            continue
        day_s = date_from_ticker(ms[0].get("ticker", ""))
        if not day_s or day_s < DATE_LO or day_s >= today:
            continue
        sid = sids.get(city)
        if not sid:
            continue
        ct = bb.close_ts(ev["markets"])
        if ct is None:
            continue
        T = ct - LEAD_H * 3600
        obs = obs_for(sid, day_s)
        feat = features_at(obs, T)
        if feat is None:
            continue
        rm = feat.pop("_rm")
        # DECISION-RELEVANT bucket = the market FAVORITE at T (highest ask among
        # between-buckets that have a quote). This is the trade you'd actually make
        # and gives a non-degenerate base rate, vs the old "bucket-containing-rm"
        # which selected ~1c spike buckets that lose ~98% (degenerate).
        best = None
        for m in ms:
            a, _ = bb.ask_bid_at(m.get("candles") or [], T)
            if a is not None and 0 < a < 100 and (best is None or a > best[1]):
                best = (m, a)
        if best is None:
            continue
        bkt, ask = best
        mid = (bkt["floor_strike"] + bkt["cap_strike"]) / 2
        feat.update(
            bucket_mid=mid,
            gap_mid_rm=mid - rm,
            gap_mid_cur=mid - feat["current_f"],
            rm_minus_floor=rm - bkt["floor_strike"],
            cap_minus_rm=bkt["cap_strike"] - rm,
            ask=ask,
            market_p=ask / 100.0,
            label=1 if bkt.get("result") == "yes" else 0,
            date=day_s, city=city,
        )
        rows.append(feat)
    return rows


def evaluate(rows: list) -> str:
    dates = sorted({r["date"] for r in rows})
    if len(dates) < 8 or len(rows) < 80:
        return f"[insufficient] only {len(rows)} rows / {len(dates)} dates"
    split = dates[int(len(dates) * (1 - TEST_FRAC))]
    tr = [r for r in rows if r["date"] < split]
    te = [r for r in rows if r["date"] >= split]
    if not tr or not te:
        return "[insufficient] empty train/test after split"

    def mat(rs, feats):
        return np.array([[r[f] for f in feats] for r in rs], dtype=float)
    ytr = np.array([r["label"] for r in tr])
    yte = np.array([r["label"] for r in te])
    mkt_te = np.array([r["market_p"] for r in te])

    def score(p):
        p = np.clip(p, 1e-6, 1 - 1e-6)
        brier = brier_score_loss(yte, p)
        try:
            auc = roc_auc_score(yte, p)
        except ValueError:
            auc = float("nan")
        return brier, auc

    results = {}
    results["MARKET (ask/100)"] = score(mkt_te)

    for label, feats in [("Model A — ASOS only", FEATS_ASOS),
                         ("Model B — ASOS + ask", FEATS_ASOS + ["ask"])]:
        Xtr, Xte = mat(tr, feats), mat(te, feats)
        # Gradient-boosted trees
        gb = HistGradientBoostingClassifier(max_depth=3, learning_rate=0.05,
                                            max_iter=300, l2_regularization=1.0,
                                            min_samples_leaf=20, random_state=0)
        gb.fit(Xtr, ytr)
        results[f"{label}  [GBM]"] = score(gb.predict_proba(Xte)[:, 1])
        # Logistic baseline
        lr = make_pipeline(StandardScaler(),
                           LogisticRegression(max_iter=2000, C=1.0))
        lr.fit(Xtr, ytr)
        results[f"{label}  [Logit]"] = score(lr.predict_proba(Xte)[:, 1])

    base_rate = yte.mean()
    mkt_brier = results["MARKET (ask/100)"][0]
    L = ["# ML Feasibility Probe — ASOS features vs the market price", "",
         f"Generated {dt.datetime.now().isoformat(timespec='seconds')}", "",
         f"One row per cached city-day event, decision time = close − {LEAD_H}h "
         f"(~midday, high still uncertain). Bucket = market FAVORITE at T (the trade "
         f"you'd make). Benchmark = that bucket's real Kalshi ask as implied P(win). "
         f"Features = ASOS trajectory up to T. Time-split OOS (test dates ≥ {split}).", "",
         f"- Train rows: **{len(tr)}**  ·  Test rows: **{len(te)}**  ·  "
         f"test win base-rate: **{base_rate:.0%}**", "",
         "| Predictor | Brier ↓ | AUC ↑ | beats market? |",
         "|-----------|---------|-------|---------------|"]
    for name, (brier, auc) in results.items():
        beats = "" if name.startswith("MARKET") else ("**YES**" if brier < mkt_brier - 1e-4 else "no")
        L.append(f"| {name} | {brier:.4f} | {auc:.3f} | {beats} |")
    L += ["", f"_Lower Brier = better calibrated. Market Brier = {mkt_brier:.4f}._", ""]
    any_beat = any(b < mkt_brier - 1e-4 for n, (b, a) in results.items() if not n.startswith("MARKET"))
    if any_beat:
        L.append("**RESULT: a model beats the market out-of-sample.** First real signal — "
                 "worth chasing a real-time ASOS feed to act on it live.")
    else:
        L.append("**RESULT: nothing beats the market.** ASOS-feature ML is dominated by the "
                 "price out-of-sample — confirms no edge in public weather data, ML included. "
                 "The price already encodes the trajectory. Only a real-time (sub-market-latency) "
                 "feed could change this; the model is not the blocker.")
    REPORT.write_text("\n".join(L) + "\n", encoding="utf-8")
    return "\n".join(L)


def main():
    print(f"[ml_probe] building rows from cache (DATE_LO={DATE_LO}, lead={LEAD_H}h)...")
    rows = build_rows()
    print(f"[ml_probe] built {len(rows)} usable rows")
    out = evaluate(rows)
    print(out)
    print(f"\n[ml_probe] wrote {REPORT}")


if __name__ == "__main__":
    main()
