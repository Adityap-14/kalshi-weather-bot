"""The decision behind each of today's peak buys. READ-ONLY."""
import json, datetime as dt
import paths

today = dt.date.today().isoformat()
rows = [json.loads(l) for l in open(paths.REPORTS / "realtime-peak-paper.jsonl", encoding="utf-8") if l.strip()]
todays = [r for r in rows if r.get("date") == today]
print(f"decision rule: live feed shows running-max held {45}min into the afternoon (UTC>=19)")
print(f"  -> buy the bucket containing that running-max, at the live ask.\n")
print(f"{'city':<13}{'runmax':>7}{'bucket':>9}{'ask paid':>9}{'fired':>8}{'feed lag':>9}{'decis lag':>10}")
for r in sorted(todays, key=lambda x: x["city"]):
    fired = r.get("fired_at", "")[11:16]
    print(f"{r['city']:<13}{r.get('running_max_f','?'):>6}F{r['floor']}-{r['cap']:<4}{r['ask']:>7}c{fired:>8}"
          f"{r.get('feed_lag_min','?'):>8}m{r.get('decision_lag_min','?'):>9}m")
