"""Cross-city relative-value feasibility screen. READ-ONLY.

Idea: the market may price each city's marginal correctly but misprice the JOINT
(correlation) between cities — a stat-arb pairs opportunity. First screen:
 1) per-city calibration: is mean(actual_high - implied_high) ~0? (marginals fair?)
 2) error structure: of the market's prediction error, how much is a COMMON same-day
    shock (correlated across cities) vs idiosyncratic? Common = potential regime signal;
    idiosyncratic = no pairs edge. Pairs RV needs predictable RELATIVE error.

Per city-day: implied_high = price-weighted center of between-buckets at ~close-8h;
actual_high = center of the bucket that settled YES. Only between-bucket winners used.
"""
from __future__ import annotations
import glob, json, statistics as st
from collections import defaultdict
import paths

CACHE = str(paths.REPORTS / "kalshi_history")
T_H = 8


def cents(d, *path):
    cur = d
    for k in path:
        cur = (cur or {}).get(k) if isinstance(cur, dict) else None
    try:
        return round(float(cur) * 100) if cur is not None else None
    except (TypeError, ValueError):
        return None


def main():
    # (date, city) -> error ; also per-city list
    by_daycity = {}
    for f in glob.glob(CACHE + r"\*\*.json"):
        try:
            ev = json.load(open(f, encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        ms = [m for m in (ev.get("markets") or [])
              if m.get("ticker", "").startswith("KXHIGH") and m.get("candles")]
        if not ms:
            continue
        # parse date + city from ticker like KXHIGHCHI-26JUN16-B75.5
        sample = ms[0]["ticker"].split("-")
        if len(sample) < 2:
            continue
        series, date = sample[0], sample[1]
        close = max((c.get("end_period_ts", 0) for m in ms for c in m["candles"]), default=0)
        num, den, actual = 0.0, 0.0, None
        for m in ms:
            flo, cap = m.get("floor_strike"), m.get("cap_strike")
            if flo is None or cap is None:
                continue
            center = (flo + cap) / 2.0
            entry = None
            for c in sorted(m["candles"], key=lambda x: x.get("end_period_ts", 0)):
                if c.get("end_period_ts", 0) <= close - T_H * 3600:
                    entry = c
            if entry is not None:
                b, a = cents(entry, "yes_bid", "close_dollars"), cents(entry, "yes_ask", "close_dollars")
                if b is not None and a is not None:
                    mid = (a + b) / 200.0   # prob 0-1
                    num += mid * center
                    den += mid
            if m.get("result") == "yes":
                actual = center
        if den <= 0 or actual is None:
            continue
        implied = num / den
        by_daycity[(date, series)] = actual - implied

    # per-city calibration
    per_city = defaultdict(list)
    per_day = defaultdict(dict)
    for (date, series), err in by_daycity.items():
        per_city[series].append(err)
        per_day[date][series] = err
    print(f"city-days: {len(by_daycity)}  cities: {len(per_city)}  days: {len(per_day)}\n")
    allerr = [e for v in per_city.values() for e in v]
    print(f"overall mean error (actual-implied): {st.mean(allerr):+.2f}F  std {st.pstdev(allerr):.2f}F")
    print("(mean ~0 = market calibrated on the level)\n")

    # error decomposition: common day-effect vs idiosyncratic
    day_means = [st.mean(d.values()) for d in per_day.values() if len(d) >= 3]
    resid = []
    for d in per_day.values():
        if len(d) >= 3:
            dm = st.mean(d.values())
            resid += [e - dm for e in d.values()]
    var_total = st.pvariance(allerr) if len(allerr) > 1 else 0
    var_day = st.pvariance(day_means) if len(day_means) > 1 else 0
    var_resid = st.pvariance(resid) if len(resid) > 1 else 0
    print(f"variance of error:        total {var_total:.2f}")
    print(f"  COMMON same-day shock:  {var_day:.2f}  ({100*var_day/var_total:.0f}% — correlated across cities)")
    print(f"  idiosyncratic (resid):  {var_resid:.2f}  ({100*var_resid/var_total:.0f}% — city-specific)")
    print("\nHigh common% = market makes correlated misses (regime signal, not pairs RV).")
    print("High idiosyncratic% = errors independent = NO cross-city pairs edge.")


if __name__ == "__main__":
    main()
