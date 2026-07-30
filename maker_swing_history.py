"""For each loop fill: did its bid EVER rise above entry (a swing-out-at-profit window),
even if it's underwater now? Pulls each bucket's candle path from fill time onward and
reports peak bid reached + best swing profit that was available. READ-ONLY."""
import json, datetime as dt
import latency_test as lt
import paths

probe = [json.loads(l) for l in open(paths.REPORTS / "maker-probe.jsonl", encoding="utf-8") if l.strip()]
seen = set()
print(f"{'city':<13}{'bucket':<9}{'entry':>6}{'peakbid':>8}{'now':>5}{'bestswing':>10}  window?")
for r in probe:
    tk = r["ticker"]
    if tk in seen:
        continue
    seen.add(tk)
    entry = r["price"]
    ts = r.get("ts")
    try:
        start = int(dt.datetime.fromisoformat(ts).timestamp())
    except Exception:
        start = 0
    series = r.get("series") or tk.split("-")[0]   # probe log omits series; derive from ticker
    try:
        cs = lt.pull_1min_candles(series, tk, start, start + 9 * 3600)
    except Exception as e:
        cs = []
    peak = None
    nowbid = None
    for c in sorted(cs, key=lambda x: x.get("end_period_ts", 0)):
        b = lt.cents(c, "yes_bid")
        if b is None:
            continue
        nowbid = b
        if peak is None or b > peak:
            peak = b
    if peak is None:
        print(f"{r['city']:<13}{tk.split('-')[-1]:<9}{entry:>6}{'--':>8}{'--':>5}{'no candles':>10}")
        continue
    best = peak - entry
    win = "YES (+%d at peak)" % best if best > 0 else "never above entry"
    print(f"{r['city']:<13}{tk.split('-')[-1]:<9}{entry:>6}{peak:>8}{(nowbid or 0):>5}{best:>+10}  {win}")
