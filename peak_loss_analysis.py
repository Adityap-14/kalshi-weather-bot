"""Classify every settled LOSS in the realtime peak ledger by failure mode. READ-ONLY.

For each loss: find the bucket that actually won (result=yes), compare to the bucket the
detector bought, and label the reason -- BREAKOUT UP (temp kept rising past our cap, the
known false-peak failure), BELOW (we overshot / feed spike), or ADJACENT (off by ~1
bucket = rounding). Also flags EXPENSIVE losses (ask>=80) = the asymmetry trap.
"""
import json, datetime as dt
import pavlov_agent_scraper as pscr
import paths

rows = [json.loads(l) for l in open(paths.REPORTS / "realtime-peak-paper.jsonl", encoding="utf-8") if l.strip()]
losses = [r for r in rows if r.get("won") is False]
cache = {}
buckets = []
for r in losses:
    key = (r["series"], r["date"])
    if key not in cache:
        try:
            cache[key] = pscr._live_event_markets(r["series"], dt.date.fromisoformat(r["date"]))
        except Exception:
            cache[key] = []
    win = next((m for m in cache[key] if m.get("result") == "yes"), None)
    wlo = win.get("floor_strike") if win else None
    wcap = win.get("cap_strike") if win else None
    flo, fcap = r["floor"], r["cap"]
    if win is None:
        cls, deg = "?no-winner", None
    elif wlo is None:                       # "below" tail: high <= wcap
        cls, deg = ("below/overshoot", flo - wcap) if wcap < flo else ("adjacent/round", 0)
    elif wcap is None:                      # "above" tail: high >= wlo
        cls, deg = ("BREAKOUT UP", wlo - fcap) if wlo > fcap else ("adjacent/round", 0)
    elif wlo > fcap:
        cls, deg = "BREAKOUT UP", wlo - fcap
    elif wcap < flo:
        cls, deg = "below/overshoot", flo - wcap
    else:
        cls, deg = "adjacent/round", 0
    buckets.append({"date": r["date"], "city": r["city"], "ours": f"{flo}-{fcap}",
                    "ask": r["ask"], "won_bucket": f"{wlo}-{wcap}" if win else "?",
                    "rm": r.get("running_max_f"), "cls": cls, "deg": deg,
                    "loss": r["net_cents"]})

print(f"LOSSES: {len(buckets)} of {len([r for r in rows if r.get('won') is not None])} settled\n")
print(f"{'date':<11}{'city':<13}{'bought':<9}{'ask':>4}{'won':>9}  {'why':<16}{'deg':>4}{'net':>5}")
for b in sorted(buckets, key=lambda x: (x["cls"], -x["ask"])):
    print(f"{b['date']:<11}{b['city']:<13}{b['ours']:<9}{b['ask']:>4}{b['won_bucket']:>9}  "
          f"{b['cls']:<16}{(b['deg'] if b['deg'] is not None else '?'):>4}{b['loss']:>5}")

from collections import Counter
print("\nby failure mode:")
c = Counter(b["cls"] for b in buckets)
for k, v in c.most_common():
    tot = sum(b["loss"] for b in buckets if b["cls"] == k)
    print(f"  {k:<18} {v:>2}  total {tot:+d}c")
exp = [b for b in buckets if b["ask"] >= 80]
print(f"\nEXPENSIVE losses (ask>=80c, the asymmetry trap): {len(exp)}  "
      f"total {sum(b['loss'] for b in exp):+d}c  (of {sum(b['loss'] for b in buckets):+d}c all losses)")
