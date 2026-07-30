"""Today's peak paper signals + where each is converging (live bid). READ-ONLY."""
import json, datetime as dt
import pavlov_agent_scraper as pscr
from structural_short_logger import top_of_book
import paths

today = dt.date.today().isoformat()
rows = [json.loads(l) for l in open(paths.REPORTS / "realtime-peak-paper.jsonl", encoding="utf-8") if l.strip()]
todays = [r for r in rows if r.get("date") == today]
print(f"peak signals today ({today}): {len(todays)}\n")
print(f"{'city':<13}{'bucket':<9}{'paid ask':>9}{'now bid':>9}{'conv':>14}")
for r in sorted(todays, key=lambda x: x["city"]):
    bid, ask, depth = top_of_book(r["ticker"])
    paid = r["ask"]
    nb = bid if bid is not None else 0
    if nb >= 90:
        conv = "-> WINNING"
    elif nb <= 10:
        conv = "-> losing"
    else:
        conv = "mid/uncertain"
    pl = (nb - paid)
    print(f"{r['city']:<13}{r['floor']}-{r['cap']:<5}{paid:>8}c{nb:>8}c{conv:>14}  (mark {pl:+d})")
