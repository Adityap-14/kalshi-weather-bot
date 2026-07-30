"""Cold-start mispricing test on Kalshi weather markets. READ-ONLY research.

Hypothesis: when a market FIRST opens (before MM/arb bots converge), early prices
are systematically less calibrated / mispriced vs late prices, creating a +EV
window for trading at/near open.

Three tests, all against real Kalshi settlement (the YES between-bucket):
1. Calibration drift: bin between-buckets by price at EARLIEST candle vs at a LATE
   candle (~12h pre-close). Is the early price LESS calibrated than the late price?
2. Open-vs-settle EV: EV of buying the favorite (and converged) bucket at the FIRST
   candle vs the late price, net of fees. Is buying at open +EV anywhere?
3. Reversion: does the bucket priced highest AT OPEN win more/less than its open
   price implies (early-favorite over/under-performance)?

Discipline:
- ONE observation per (event, bucket) for calibration; ONE per event for fav tests.
- Train/test split BY DATE (month). A real edge must hold in BOTH halves after fees.
- Fees via bb.fee_cents on entry, hold-to-settle.

Run: python cold_start_agent.py
"""

from __future__ import annotations

import math
import statistics as st
import sys
from collections import defaultdict

sys.path.insert(0, r"C:\Users\prabh\Downloads\Hackerthon\kalshi-bot")
import big_backtest as bb  # noqa: E402

# Console may be cp1252 on Windows; ensure unicode (¢) prints without mojibake.
try:
    sys.stdout.reconfigure(encoding="utf-8")
except (AttributeError, ValueError):
    pass

OUT = r"C:\Reports\PurpleSalmon\cold-start-report.md"

LATE_H = 12          # "late" reference: candle ~12h before close
SECS_PER_HOUR = 3600
# Train/test split by month. First-half months = train, second-half = test.
# Months present in the cache (weather series), ordered chronologically.
MONTH_ORDER = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN",
               "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]


# --------------------------------------------------------------------------- #
# Candle access helpers (built on bb)
# --------------------------------------------------------------------------- #
def open_ts(market: dict) -> int | None:
    import datetime as dt
    s = market.get("open_time")
    if not s:
        return None
    try:
        return int(dt.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp())
    except ValueError:
        return None


def event_open_ts(markets: list[dict]) -> int | None:
    """Earliest open_time across the event's markets."""
    opens = [o for o in (open_ts(m) for m in markets) if o is not None]
    return min(opens) if opens else None


def first_candle_after(candles: list[dict], open_t: int) -> dict | None:
    """First candle strictly after the open (the earliest tradable snapshot)."""
    for c in candles:
        ts = c.get("end_period_ts")
        if ts is not None and ts >= open_t:
            return c
    return None


def ask_at_first(candles: list[dict], open_t: int) -> int | None:
    c = first_candle_after(candles, open_t)
    return bb._cents(c, "yes_ask") if c else None


def first_candle_offset_hours(candles: list[dict], open_t: int, close_t: int) -> float | None:
    """Hours-before-close of the earliest candle (how 'early' the open snapshot is)."""
    c = first_candle_after(candles, open_t)
    if not c:
        return None
    ts = c.get("end_period_ts")
    if ts is None:
        return None
    return (close_t - ts) / SECS_PER_HOUR


# --------------------------------------------------------------------------- #
# Observation extraction
# --------------------------------------------------------------------------- #
def is_train(month: str) -> bool:
    """Split by date: earlier-half months = train, later-half = test.

    Determined dynamically from months actually present (see build()).
    """
    return month in _TRAIN_MONTHS


_TRAIN_MONTHS: set[str] = set()


def collect() -> tuple[list[dict], list[dict], dict]:
    """Returns (bucket_obs, event_obs, meta).

    bucket_obs: one row per (event, bucket) with early/late asks + win flag.
    event_obs:  one row per event with favorite-at-open/at-late + converged info.
    """
    events = bb.load_events()
    bucket_obs: list[dict] = []
    event_obs: list[dict] = []
    months_seen: set[str] = set()
    month_counts: dict[str, int] = defaultdict(int)
    offsets: list[float] = []

    for ev in events:
        # weather only (skip sports etc.)
        series = ev.get("series", "")
        if not series.startswith("KXHIGH"):
            continue
        bs = bb.betweens(ev)
        if len(bs) < 3:
            continue
        ct = bb.close_ts(ev["markets"])
        ot = event_open_ts(ev["markets"])
        if ct is None or ot is None:
            continue
        mo = bb.month_of(ev["event"])
        months_seen.add(mo)
        month_counts[mo] += 1
        yes_tk = bb.yes_between_ticker(ev)
        late_target = ct - LATE_H * SECS_PER_HOUR

        early_asks: list[int | None] = []
        late_asks: list[int | None] = []
        wins: list[bool] = []
        for b in bs:
            candles = b.get("candles") or []
            ea = ask_at_first(candles, ot)
            la, _bid = bb.ask_bid_at(candles, late_target)
            is_yes = (b.get("ticker") == yes_tk)
            early_asks.append(ea)
            late_asks.append(la)
            wins.append(is_yes)
            off = first_candle_offset_hours(candles, ot, ct)
            if off is not None:
                offsets.append(off)
            # one bucket observation (need a valid early or late price)
            bucket_obs.append({
                "event": ev["event"], "month": mo,
                "early_ask": ea, "late_ask": la, "win": is_yes,
            })

        # favorite-at-open and favorite-at-late (one event obs)
        valid_early = [(i, a) for i, a in enumerate(early_asks)
                       if a is not None and 0 < a < 100]
        valid_late = [(i, a) for i, a in enumerate(late_asks)
                      if a is not None and 0 < a < 100]
        if not valid_early or not valid_late:
            continue
        fav_open_i, fav_open_ask = max(valid_early, key=lambda x: x[1])
        fav_late_i, fav_late_ask = max(valid_late, key=lambda x: x[1])
        # the bucket that eventually wins (the converged truth)
        win_idx = next((i for i, w in enumerate(wins) if w), None)

        event_obs.append({
            "event": ev["event"], "month": mo,
            "fav_open_i": fav_open_i, "fav_open_ask": fav_open_ask,
            "fav_open_win": wins[fav_open_i],
            "fav_late_i": fav_late_i, "fav_late_ask": fav_late_ask,
            "fav_late_win": wins[fav_late_i],
            # buy the eventual-winner bucket at open (oracle-style upper bound on EV)
            "winner_open_ask": (early_asks[win_idx] if win_idx is not None else None),
            "winner_late_ask": (late_asks[win_idx] if win_idx is not None else None),
            "has_winner": win_idx is not None,
        })

    meta = {
        "n_events": len(event_obs),
        "months": sorted(months_seen, key=lambda m: MONTH_ORDER.index(m)
                         if m in MONTH_ORDER else 99),
        "month_counts": dict(month_counts),
        "first_candle_offset_median_h": (st.median(offsets) if offsets else None),
        "first_candle_offset_p10_h": (sorted(offsets)[len(offsets)//10]
                                      if len(offsets) >= 10 else None),
    }
    return bucket_obs, event_obs, meta


# --------------------------------------------------------------------------- #
# Calibration
# --------------------------------------------------------------------------- #
PRICE_BINS = [(1, 10), (11, 20), (21, 30), (31, 40), (41, 50),
              (51, 60), (61, 70), (71, 80), (81, 90), (91, 99)]


def calibration(rows: list[dict], ask_key: str) -> list[dict]:
    """For each price bin: N, mean price, realized win%, abs calibration error."""
    out = []
    for lo, hi in PRICE_BINS:
        sub = [r for r in rows if r[ask_key] is not None and lo <= r[ask_key] <= hi]
        if not sub:
            out.append({"lo": lo, "hi": hi, "n": 0, "mean_price": 0.0,
                        "win_pct": 0.0, "abs_err": 0.0})
            continue
        mean_price = st.mean(r[ask_key] for r in sub)
        win_pct = 100.0 * sum(1 for r in sub if r["win"]) / len(sub)
        out.append({"lo": lo, "hi": hi, "n": len(sub),
                    "mean_price": mean_price, "win_pct": win_pct,
                    "abs_err": abs(win_pct - mean_price)})
    return out


def weighted_cal_error(bins: list[dict]) -> float:
    """N-weighted mean absolute calibration error (price vs realized win%), in pts."""
    tot_n = sum(b["n"] for b in bins)
    if not tot_n:
        return 0.0
    return sum(b["abs_err"] * b["n"] for b in bins) / tot_n


def brier(rows: list[dict], ask_key: str) -> tuple[float, int]:
    """Brier score using ask/100 as P(win). Lower = better calibrated/sharper."""
    sub = [r for r in rows if r[ask_key] is not None and 0 < r[ask_key] < 100]
    if not sub:
        return 0.0, 0
    s = sum(((r[ask_key] / 100.0) - (1.0 if r["win"] else 0.0)) ** 2 for r in sub)
    return s / len(sub), len(sub)


# --------------------------------------------------------------------------- #
# EV of buying at open vs late, net of fee, hold-to-settle
# --------------------------------------------------------------------------- #
def settle_net(ask: int | None, is_win: bool) -> float | None:
    """Net cents from buying YES at `ask`, hold to settle. Uses bb.fee_cents."""
    if ask is None or ask <= 0 or ask >= 100:
        return None
    payoff = 100 if is_win else 0
    return payoff - ask - bb.fee_cents(ask)


def policy_ev(event_rows: list[dict], ask_key: str, win_key: str) -> tuple[int, float, float]:
    """N, win%, EV cents/contract for a favorite policy at given entry."""
    nets, wins = [], 0
    for r in event_rows:
        net = settle_net(r.get(ask_key), r.get(win_key, False))
        if net is None:
            continue
        nets.append(net)
        if r.get(win_key):
            wins += 1
    n = len(nets)
    if not n:
        return 0, 0.0, 0.0
    return n, 100.0 * wins / n, sum(nets) / n


# --------------------------------------------------------------------------- #
# Report
# --------------------------------------------------------------------------- #
def fmt_cal_table(bins: list[dict]) -> list[str]:
    L = ["| Price bin | N | Mean price | Realized win% | |err| pts |",
         "|-----------|---|-----------|---------------|----------|"]
    for b in bins:
        if b["n"] == 0:
            continue
        L.append(f"| {b['lo']}-{b['hi']} | {b['n']} | {b['mean_price']:.1f} | "
                 f"{b['win_pct']:.1f} | {b['abs_err']:.1f} |")
    return L


def build() -> None:
    global _TRAIN_MONTHS
    bucket_obs, event_obs, meta = collect()

    # date split by month. Use only months with a meaningful sample (>=100 events)
    # so neither half is dominated by a tiny month; earlier large months = train.
    present = meta["months"]
    counts = meta["month_counts"]
    big_months = [m for m in present if counts.get(m, 0) >= 100]
    if len(big_months) >= 2:
        half = len(big_months) // 2
        _TRAIN_MONTHS = set(big_months[:half])
        # ignore tiny months entirely for the train/test edge call
        meta["excluded_months"] = [m for m in present if m not in big_months]
        present = big_months
    else:
        half = len(present) // 2 if len(present) > 1 else 1
        _TRAIN_MONTHS = set(present[:half]) if present else set()
        meta["excluded_months"] = []
    train_months = sorted(_TRAIN_MONTHS, key=lambda m: MONTH_ORDER.index(m)
                          if m in MONTH_ORDER else 99)
    test_months = [m for m in present if m not in _TRAIN_MONTHS]
    eval_months = set(present)  # only big months count toward train/test

    def split(rows):
        tr = [r for r in rows if r["month"] in _TRAIN_MONTHS]
        te = [r for r in rows if r["month"] in eval_months
              and r["month"] not in _TRAIN_MONTHS]
        return tr, te

    bo_tr, bo_te = split(bucket_obs)
    eo_tr, eo_te = split(event_obs)

    L: list[str] = ["# Cold-Start Mispricing Test (Kalshi weather markets)", ""]
    L.append("READ-ONLY research. Tests whether prices at market OPEN are less "
             "calibrated / more mispriced than LATE prices (~12h pre-close), which "
             "would create a +EV window for trading near open.")
    L.append("")
    L.append("## Setup")
    L.append(f"- Weather events analyzed: **{meta['n_events']}** (KXHIGH* series, "
             "between-buckets, >=3 buckets).")
    counts = meta["month_counts"]
    L.append(f"- Months present (event counts): "
             f"{', '.join(f'{m}={counts.get(m,0)}' for m in meta['months'])}")
    if meta.get("excluded_months"):
        L.append(f"- Months too small for a balanced split (excluded from train/test "
                 f"edge call): {', '.join(meta['excluded_months'])}")
    L.append(f"- **Train** (earlier): {', '.join(train_months)}  |  "
             f"**Test** (later): {', '.join(test_months) or '(none)'}")
    if meta["first_candle_offset_median_h"] is not None:
        L.append(f"- Earliest candle is a median **{meta['first_candle_offset_median_h']:.1f}h** "
                 f"before close (p10 {meta['first_candle_offset_p10_h']:.1f}h). "
                 "Markets open ~39h pre-close; 'open' snapshot = first candle after open_time.")
    L.append(f"- 'Late' = candle {LATE_H}h before close. Entry = yes_ask; settle vs real "
             "Kalshi result; net of bb.fee_cents; hold to settle.")
    L.append("- ONE bucket-obs per (event,bucket); ONE event-obs per event.")
    L.append("")

    # ---- Test 1: Calibration drift ---- #
    L.append("## Test 1 - Calibration: early (open) price vs late price")
    L.append("If early prices are less calibrated, |realized win% - price| should be "
             "LARGER for the early column. Brier lower = sharper.")
    for label, rows in [("TRAIN", bo_tr), ("TEST", bo_te)]:
        if not rows:
            continue
        L.append(f"\n### {label}")
        early_bins = calibration(rows, "early_ask")
        late_bins = calibration(rows, "late_ask")
        e_err = weighted_cal_error(early_bins)
        l_err = weighted_cal_error(late_bins)
        e_brier, e_n = brier(rows, "early_ask")
        l_brier, l_n = brier(rows, "late_ask")
        L.append(f"\n**Open-price calibration** (N={e_n}, wtd |err|={e_err:.2f} pts, "
                 f"Brier={e_brier:.4f})")
        L += fmt_cal_table(early_bins)
        L.append(f"\n**Late-price calibration** (N={l_n}, wtd |err|={l_err:.2f} pts, "
                 f"Brier={l_brier:.4f})")
        L += fmt_cal_table(late_bins)
        verdict = ("EARLY less calibrated (supports cold-start)"
                   if e_err > l_err + 1.0 else
                   "no meaningful early miscalibration")
        L.append(f"\n_{label} summary: open wtd|err| {e_err:.2f} vs late {l_err:.2f} -> "
                 f"{verdict}. Brier open {e_brier:.4f} vs late {l_brier:.4f}._")
    L.append("")

    # ---- Test 2: Open-vs-settle EV ---- #
    L.append("## Test 2 - EV of buying at OPEN vs LATE (net of fees, hold-to-settle)")
    L.append("Favorite-at-open = highest-ask bucket at first candle. "
             "Favorite-at-late = highest-ask at 12h pre-close. "
             "Winner-at-open = buy the eventual YES bucket at open (oracle upper bound; "
             "NOT tradable, shows whether ANY open price was underpriced).")
    L.append("\n| Split | Policy | Entry | N | Win% | EV ¢/contract |")
    L.append("|-------|--------|-------|---|------|---------------|")
    for label, rows in [("TRAIN", eo_tr), ("TEST", eo_te)]:
        if not rows:
            continue
        specs = [
            ("favorite", "open", "fav_open_ask", "fav_open_win"),
            ("favorite", "late", "fav_late_ask", "fav_late_win"),
            ("winner(oracle)", "open", "winner_open_ask", "has_winner"),
            ("winner(oracle)", "late", "winner_late_ask", "has_winner"),
        ]
        for pol, entry, ak, wk in specs:
            n, w, ev = policy_ev(rows, ak, wk)
            L.append(f"| {label} | {pol} | {entry} | {n} | {w:.1f}% | {ev:+.2f} |")
    L.append("\n_If 'favorite open' EV is materially > 'favorite late' EV in BOTH "
             "train and test, that's a tradable cold-start edge. The winner(oracle) "
             "row bounds the best case if you could pick the right bucket._")
    L.append("")

    # ---- Test 3: Early-favorite reversion ---- #
    L.append("## Test 3 - Early-favorite reversion")
    L.append("Group events by the open-favorite's open ask. If realized win% of the "
             "open-favorite is BELOW its open price, early favorites are OVERPRICED "
             "(fade them); if ABOVE, early favorites are UNDERPRICED (back them).")
    L.append("\n| Split | Open-fav ask band | N | Mean open ask | Realized win% | win%-price |")
    L.append("|-------|-------------------|---|---------------|---------------|-----------|")
    rev_bands = [(1, 30), (31, 45), (46, 60), (61, 80), (81, 99)]
    for label, rows in [("TRAIN", eo_tr), ("TEST", eo_te)]:
        if not rows:
            continue
        for lo, hi in rev_bands:
            sub = [r for r in rows if lo <= r["fav_open_ask"] <= hi]
            if not sub:
                continue
            mp = st.mean(r["fav_open_ask"] for r in sub)
            wp = 100.0 * sum(1 for r in sub if r["fav_open_win"]) / len(sub)
            L.append(f"| {label} | {lo}-{hi} | {len(sub)} | {mp:.1f} | {wp:.1f} | "
                     f"{wp - mp:+.1f} |")
    L.append("")

    # ---- Verdict ---- #
    L.append("## Verdict")
    # compute the key train/test comparison programmatically for an honest call
    def fav_open_vs_late(rows):
        _, _, ev_open = policy_ev(rows, "fav_open_ask", "fav_open_win")
        _, _, ev_late = policy_ev(rows, "fav_late_ask", "fav_late_win")
        return ev_open, ev_late
    tr_open, tr_late = fav_open_vs_late(eo_tr) if eo_tr else (0, 0)
    te_open, te_late = fav_open_vs_late(eo_te) if eo_te else (0, 0)
    cal_tr_e = weighted_cal_error(calibration(bo_tr, "early_ask")) if bo_tr else 0
    cal_tr_l = weighted_cal_error(calibration(bo_tr, "late_ask")) if bo_tr else 0
    cal_te_e = weighted_cal_error(calibration(bo_te, "early_ask")) if bo_te else 0
    cal_te_l = weighted_cal_error(calibration(bo_te, "late_ask")) if bo_te else 0

    edge_train = tr_open > 0 and tr_open > tr_late
    edge_test = te_open > 0 and te_open > te_late
    early_worse_train = cal_tr_e > cal_tr_l + 1.0
    early_worse_test = cal_te_e > cal_te_l + 1.0

    L.append(f"- Favorite EV at open vs late: TRAIN {tr_open:+.2f} vs {tr_late:+.2f}; "
             f"TEST {te_open:+.2f} vs {te_late:+.2f} (¢/contract).")
    L.append(f"- Calibration |err|: open vs late: TRAIN {cal_tr_e:.2f} vs {cal_tr_l:.2f}; "
             f"TEST {cal_te_e:.2f} vs {cal_te_l:.2f} pts.")
    if edge_train and edge_test:
        L.append("- **VERDICT: A cold-start +EV window appears in BOTH train and test.** "
                 "Buying the favorite at open beats buying it late and is positive net of "
                 "fees. Treat with caution (see caveats) but this is the rare survivor.")
    elif early_worse_train and early_worse_test and not (edge_train and edge_test):
        L.append("- **VERDICT: Early prices are measurably LESS calibrated in both halves, "
                 "but that miscalibration is NOT tradable as +EV at open** (favorite-open EV "
                 "is not positive / not better than late after fees). Noise, not edge.")
    else:
        L.append("- **VERDICT: NO cold-start edge.** Early prices are about as calibrated as "
                 "late prices and/or buying at open is not +EV and does not beat late entry "
                 "in both halves after fees. Consistent with bots pricing new listings fast.")
    L.append("")
    L.append("### Caveats")
    L.append("- 'Open' here = first hourly candle after open_time (~38h pre-close); the very "
             "first seconds of trading are not captured, and liquidity/spread at open is not "
             "modeled (we use yes_ask close).")
    L.append("- winner(oracle) requires knowing the result in advance; it is a diagnostic "
             "upper bound, NOT a strategy.")
    L.append("- Single weather domain, ~one season of data; regimes can shift.")

    with open(OUT, "w", encoding="utf-8") as fh:
        fh.write("\n".join(L))
    print("\n".join(L))
    print(f"\nWrote {OUT}")


if __name__ == "__main__":
    build()
