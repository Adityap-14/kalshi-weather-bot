"""Maker probe P&L: realized (settled + sells) + open mark-to-market. READ-ONLY."""
import json
from kalshi_auth import KalshiClient
from structural_short_logger import top_of_book
import paths

c = KalshiClient()
bal = (c.get_balance() or {}).get("balance")
print("balance:", bal, "c")
p = (c.get_positions() or {}).get("market_positions") or []
realized = 0.0
mtm = 0.0
print("\n-- positions --")
for x in p:
    rp = float(x.get("realized_pnl_dollars") or 0)
    pos = float(x.get("position_fp") or 0)
    realized += rp
    note = ""
    if pos:
        bid, ask, depth = top_of_book(x["ticker"])
        cost = float(x.get("market_exposure_dollars") or 0)        # cost basis of open contracts
        markval = (bid / 100.0 * pos) if bid is not None else 0.0   # current sell-into-bid value
        unreal = markval - cost
        mtm += unreal
        note = f"OPEN qty{pos:.0f} cost ${cost:.2f} markbid ${markval:.2f} unreal ${unreal:+.2f}"
    if rp or pos:
        print(f"  {x['ticker']:<28} realized ${rp:+.2f}  {note}")
print(f"\nrealized P&L (lifetime, settled+closed): ${realized:+.2f}")
print(f"open positions mark-to-bid:             ${mtm/100:+.2f}")

# sells today
slog = paths.REPORTS / "maker-sell-longshots.jsonl"
if slog.exists():
    sells = [json.loads(l) for l in slog.read_text(encoding="utf-8").splitlines() if l.strip()]
    ok = [s for s in sells if s.get("resp") and (s["resp"].get("order") or {}).get("order_id")]
    print(f"\nsells logged: {len(sells)} (filled orders: {len(ok)})")
