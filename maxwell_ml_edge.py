"""Trend hunt + ML edge test on Maxwell's boxes. READ-ONLY.

Core question (and exactly what his planned v2 ML must do): can ANY feature or
model predict box hits BETTER than the box cost (the market's own probability)
already does, out of sample? If not, ML can't manufacture an edge.

Settlement from the candle cache, handling terminal (edge) buckets so under-misses
count. market_prob = box_cost/100 (his STATED cost — generous to the model, since
real ask runs ~6c higher; if the model can't beat the cheap cost it can't beat real).
"""
from __future__ import annotations
import glob, os, json, statistics as st
from collections import defaultdict
import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score, brier_score_loss
import big_maxwell_backtest as bm

REPORTS = r"C:\Reports\PurpleSalmon"


def yes_value(ms):
    y = next((m for m in ms if m.get("result") == "yes"), None)
    if not y:
        return None
    t = y.get("strike_type")
    f, c = y.get("floor_strike"), y.get("cap_strike")
    if t == "between" and f is not None and c is not None:
        return (f + c) / 2
    if t == "less" and c is not None:
        return c - 0.5          # high at/below cap -> under the box
    if t == "greater" and f is not None:
        return f + 0.5          # high at/above floor -> over the box
    return None


def collect():
    rows = []
    for folder in sorted(glob.glob(os.path.join(REPORTS, "2026-*"))):
        code = bm.datecode(os.path.basename(folder))
        if not code:
            continue
        p_ = os.path.join(folder, "pdf-extraction-cache.json")
        if not os.path.exists(p_):
            continue
        try:
            ext = json.load(open(p_, encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        for p in (ext.get("extraction") or {}).get("analyzed_positions") or []:
            if p.get("pdf_status") != "APPROVED":
                continue
            series = bm.CITY_SERIES.get(p.get("city"))
            bf, bc = p.get("box_floor_f"), p.get("box_ceiling_f")
            cost = p.get("kalshi_box_cost_cents")
            nws = p.get("live_nws_f") or p.get("pdf_nws_f")
            om = p.get("live_om_f") or p.get("pdf_om_f")
            if not series or None in (bf, bc, cost, nws, om) or not (0 < cost < 100):
                continue
            ev = bm.load_event(series, code)
            if not ev:
                continue
            hv = yes_value(ev["markets"])
            if hv is None:
                continue
            hit = 1 if bf <= hv <= bc else 0
            peak = p.get("peak_so_far_f")
            nxt = p.get("hourly_next_6h_max_f")
            mid = (bf + bc) / 2
            rows.append({
                "date": os.path.basename(folder), "city": p.get("city"),
                "month": code[2:5], "tier": p.get("margin_tier") or "?",
                "cost": cost, "hit": hit, "conf": p.get("pdf_v7_confidence") or 90,
                "om_nws": om - nws, "om_floor": om - bf, "nws_floor": nws - bf,
                "nws_ceil": nws - bc,
                "peak_floor": (peak - bf) if peak is not None else 0.0,
                "next_mid": (nxt - mid) if nxt is not None else 0.0,
            })
    return rows


def trend(rows, key, label):
    print(f"\n{label} (hit% vs box cost; excess = market mispricing):")
    g = defaultdict(list)
    for r in rows:
        g[r[key]].append(r)
    for k in sorted(g, key=lambda x: -len(g[x])):
        s = g[k]
        if len(s) < 5:
            continue
        h = 100 * sum(r["hit"] for r in s) / len(s)
        c = st.mean(r["cost"] for r in s)
        print(f"   {str(k):<14} N={len(s):>3}  hit {h:>3.0f}%  cost {c:>3.0f}c  excess {h-c:+.0f}")


def main():
    rows = collect()
    n = len(rows)
    print(f"Picks with features + settlement: {n}")
    base_h = 100 * sum(r["hit"] for r in rows) / n
    base_c = st.mean(r["cost"] for r in rows)
    print(f"Baseline: hit {base_h:.0f}%  avg cost {base_c:.0f}c  excess {base_h-base_c:+.0f}c "
          f"(positive = stated cost too cheap; real ask ~+6c kills it)")

    # ---- TREND HUNT ----
    rows_g = rows[:]
    for r in rows_g:
        r["om_floor_band"] = ("OM<=floor-2" if r["om_floor"] <= -2 else
                              "OM>=ceil+1" if r["om_floor"] > (r["nws_ceil"]) else "OM mid")
        r["conf_band"] = "98" if r["conf"] >= 98 else ("95-97" if r["conf"] >= 95 else "<95")
    trend(rows_g, "city", "BY CITY")
    trend(rows_g, "tier", "BY MARGIN TIER")
    trend(rows_g, "month", "BY MONTH")
    trend(rows_g, "conf_band", "BY CONFIDENCE")

    # ---- ML TEST: can a model beat the market price OOS? ----
    feats = ["om_nws", "om_floor", "nws_floor", "nws_ceil", "conf",
             "peak_floor", "next_mid", "cost"]
    X = np.array([[r[f] for f in feats] for r in rows])
    y = np.array([r["hit"] for r in rows])
    mkt = np.array([r["cost"] / 100 for r in rows])
    dates = sorted(set(r["date"] for r in rows))
    cut = dates[len(dates) // 2]
    tr = np.array([r["date"] < cut for r in rows])
    te = ~tr
    print(f"\n=== ML TEST (logistic reg) — train {tr.sum()}, test {te.sum()} ===")
    if tr.sum() < 20 or te.sum() < 20 or len(set(y[tr])) < 2:
        print("  too few samples / one class — inconclusive")
        return
    mu, sd = X[tr].mean(0), X[tr].std(0) + 1e-9
    clf = LogisticRegression(max_iter=1000, C=0.5)
    clf.fit((X[tr] - mu) / sd, y[tr])
    pm = clf.predict_proba((X[te] - mu) / sd)[:, 1]
    # does the model predict hits better than the market price (box cost)?
    try:
        auc_m = roc_auc_score(y[te], pm)
        auc_k = roc_auc_score(y[te], mkt[te])
        print(f"  AUC  model {auc_m:.2f}  vs  market-price {auc_k:.2f}  "
              f"({'model better' if auc_m>auc_k else 'market better/tie'})")
        print(f"  Brier model {brier_score_loss(y[te],pm):.3f}  vs market {brier_score_loss(y[te],mkt[te]):.3f}")
    except ValueError:
        print("  AUC undefined (one class in test)")
    # edge test: buy where model says underpriced vs market
    edge = pm - mkt[te]
    yte, cte = y[te], np.array([r["cost"] for r in rows])[te]
    for thr in (0.05, 0.10):
        sel = edge > thr
        if sel.sum() >= 3:
            evs = np.where(yte[sel] == 1, 100 - cte[sel], -cte[sel])
            print(f"  buy where model_prob > market+{int(thr*100)}c: N={sel.sum()} "
                  f"win {100*yte[sel].mean():.0f}% EV {evs.mean():+.1f}c/box")
        else:
            print(f"  buy where model_prob > market+{int(thr*100)}c: N={sel.sum()} (too few)")
    print("\n  Interpretation: model beats market only if AUC>market AND the "
          "'underpriced' buys are +EV OOS. Otherwise ML adds nothing over the price.")


if __name__ == "__main__":
    main()
