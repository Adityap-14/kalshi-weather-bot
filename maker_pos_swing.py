"""For each held maker position: can it be sold NOW (is there a bid + depth), and at a
profit vs entry? 'Swingable' = real bid to exit into. READ-ONLY."""
from kalshi_auth import KalshiClient
from structural_short_logger import top_of_book

c = KalshiClient()
pos = [x for x in ((c.get_positions() or {}).get("market_positions") or [])
       if float(x.get("position_fp") or 0)]
print(f"held positions: {len(pos)}\n")
print(f"{'ticker':<26}{'entry':>6}{'bid':>5}{'ask':>5}{'depth':>7}{'sell-now':>9}  swingable?")
tot_now = 0
for x in pos:
    tk = x["ticker"]
    qty = float(x["position_fp"])
    entry = round(float(x.get("total_traded_dollars") or 0) / qty * 100) if qty else 0
    bid, ask, depth = top_of_book(tk)
    if bid is None:
        print(f"{tk:<26}{entry:>6}{'--':>5}{'--':>5}{'--':>7}{'no bid':>9}  NO (no market)")
        continue
    sellnow = bid - entry          # sell at bid (cross spread to exit)
    tot_now += bid
    liquid = depth is not None and depth >= 1
    profit = sellnow > 0
    tag = ("YES +profit" if (liquid and profit) else
           "yes (at loss)" if liquid else "thin/none")
    print(f"{tk:<26}{entry:>6}{bid:>5}{ask:>5}{(depth or 0):>7.0f}{sellnow:>+9}  {tag}")
print(f"\nmark-to-bid total if sold everything now: {tot_now}c "
      f"(vs cost; held to settle is separate)")
