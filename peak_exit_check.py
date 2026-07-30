"""Show the intraday bid path of the big expensive peak losers — could a stop/exit help?
READ-ONLY. For each, print the bid each time it changes from signal time onward."""
import json, datetime as dt
import latency_test as lt
import paths

rows = [json.loads(l) for l in open(paths.REPORTS / "realtime-peak-paper.jsonl", encoding="utf-8") if l.strip()]
targets = {("2026-06-15", "DC"), ("2026-06-15", "Miami"), ("2026-06-15", "Philadelphia")}
for r in rows:
    if (r["date"], r["city"]) not in targets or r.get("won") is not False:
        continue
    tk, ser, sig = r["ticker"], r["series"], r["sig_obs_ts"]
    try:
        cs = lt.pull_1min_candles(ser, tk, sig - 1800, sig + 5 * 3600)
    except Exception as e:
        print(f"{r['city']}: candle pull failed: {e}")
        continue
    bucket = tk.split("-")[-1]
    print(f"\n=== {r['city']} {bucket}  bought @ {r['ask']}c (entry bid {r['bid']}c) -> LOST ===")
    last = None
    for c in cs:
        b, a = lt.cents(c, "yes_bid"), lt.cents(c, "yes_ask")
        t = dt.datetime.utcfromtimestamp(c.get("end_period_ts", 0)).strftime("%H:%M")
        if b != last:
            print(f"  {t}Z  bid {b}  ask {a}")
            last = b
