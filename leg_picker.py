"""Leg-picker test: can a physical-forecast model beat the market's leg pick? READ-ONLY.

The sim showed: each +1 point of winning-leg accuracy above the market's 43% = +1c/
contract. So the only edge is picking the winning 2-degree bucket more accurately than
the market. This tests whether a forecast model built from PHYSICAL signals
(NWS + OpenMeteo, NO market price) does that — on the historical days.

  model_high   = mean(morning NWS, OpenMeteo)  [pure forecast, market excluded]
  model bucket = the between-bucket containing it
  market favorite = highest-ask between-bucket in the morning
  winner       = bucket containing the realized high
Compare model leg-accuracy vs market leg-accuracy. If model <= market, the market
already extracts the forecast (no independent edge). If model > market, real signal.
"""

from __future__ import annotations

import json

import confluence_backtest as cb


def main():
    days = [d for d in cb.discover_days() if all(cb.coverage(d).values())]
    model_hit = market_hit = both = n = 0
    model_ev_num = 0.0; model_ev_n = 0
    for day in days:
        try:
            prices = json.loads((day / "kalshi-prices.json").read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        buckets = cb.load_city_buckets(prices)
        frows = cb.load_forecast_rows(day / "forecast-history.jsonl")
        actuals = cb.actual_highs_from_forecast(frows)
        pt, ps = cb.load_price_timeline(day / "kalshi-history.jsonl")
        for city, rows in frows.items():
            if city not in buckets or city not in actuals:
                continue
            rows = sorted(rows, key=lambda r: r.get("ts") or "")
            # morning physical forecast (no market): mean of NWS + OpenMeteo
            nws = next((cb._f(r.get("nws_high_f")) for r in rows if r.get("nws_high_f") is not None), None)
            om = next((cb._f(r.get("om_high_f")) for r in rows if r.get("om_high_f") is not None), None)
            vals = [v for v in (nws, om) if v is not None]
            if not vals:
                continue
            model_high = sum(vals) / len(vals)
            model_bk = cb.bucket_for_high(buckets[city], model_high)
            win_bk = cb.bucket_for_high(buckets[city], actuals[city])
            if win_bk is None:
                continue
            n += 1
            # market favorite at morning
            first_ts = cb._parse_ts(rows[0].get("ts"))
            morn = cb.asks_at_or_before(pt, ps, first_ts) if first_ts else {}
            fav = None; best = -1
            for b in buckets[city]:
                a = morn.get(b.ticker)
                if a is not None and a > best:
                    best = a; fav = b
            m_ok = model_bk is not None and model_bk.ticker == win_bk.ticker
            f_ok = fav is not None and fav.ticker == win_bk.ticker
            model_hit += m_ok; market_hit += f_ok; both += (m_ok and f_ok)
            # EV of buying the model's bucket at its morning ask
            if model_bk is not None:
                a = morn.get(model_bk.ticker)
                if a is not None and 0 < a < 100:
                    model_ev_num += (100 if m_ok else 0) - a - cb._fee_cents(a)
                    model_ev_n += 1
    report(n, model_hit, market_hit, both, model_ev_num, model_ev_n)


def report(n, model_hit, market_hit, both, ev_num, ev_n):
    L = ["# Leg-Picker: physical-forecast model vs market leg accuracy", ""]
    if n == 0:
        L.append("No data."); open(r"C:\Reports\PurpleSalmon\leg-picker-report.md","w").write("\n".join(L)); print("no data"); return
    ma = 100 * model_hit / n; ka = 100 * market_hit / n
    L.append(f"City-days: {n}")
    L.append(f"- **Market** picks the winning bucket: **{ka:.0f}%**")
    L.append(f"- **Model** (NWS+OM, no market) picks it: **{ma:.0f}%**")
    L.append(f"- Both right on same day: {100*both/n:.0f}%")
    L.append(f"- Model edge over market: **{ma-ka:+.0f} points** "
             f"(each point ≈ +1¢/contract)")
    if ev_n:
        L.append(f"- Buying the model's bucket at morning ask: EV {ev_num/ev_n:+.1f}¢/contract (N={ev_n})")
    L.append("")
    L.append("## Read")
    L.append("Model > market by several points AND positive EV => a real forecast edge "
             "(the logic-engine path is worth scaling). Model ~ market => the market "
             "already extracts the public forecast; no independent edge from reasoning "
             "over the same data. NOTE: small N — treat as directional, not proof.")
    open(r"C:\Reports\PurpleSalmon\leg-picker-report.md", "w", encoding="utf-8").write("\n".join(L))
    print("\n".join(L).replace("≈", "~").replace("¢", "c").replace("=>", "=>").replace("−", "-").encode("ascii", "replace").decode())
    print("\nWrote leg-picker-report.md")


if __name__ == "__main__":
    main()
