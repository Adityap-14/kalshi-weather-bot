"""Quick account + position status check."""
from kalshi_auth import KalshiClient

c = KalshiClient()
bal = c.get_balance()
print(f"BALANCE: ${bal['balance']/100:.2f}  portfolio_value: ${bal.get('portfolio_value',0)/100:.2f}")

pos = c.get_positions()
mp = (pos or {}).get("market_positions") or []
print(f"\nPOSITIONS ({len(mp)}):")
for p in sorted(mp, key=lambda x: x["ticker"]):
    fp = float(p.get("position_fp") or 0)
    rpl = float(p.get("realized_pnl_dollars") or 0)
    expo = float(p.get("market_exposure_dollars") or 0)
    fees = float(p.get("fees_paid_dollars") or 0)
    flag = "HOLDING" if fp != 0 else "CLOSED"
    print(f"  {p['ticker']:<38} qty={fp:>6.1f}  expo=${expo:>6.2f}  realized=${rpl:>+6.2f}  fees=${fees:.2f}  {flag}")

orders = c.get_orders(status="resting")
ords = (orders or {}).get("orders") or []
print(f"\nRESTING ORDERS ({len(ords)}):")
for o in ords:
    print(f"  {o.get('ticker'):<38} {o.get('action')} {o.get('side')} @ {o.get('yes_price')}c  count={o.get('remaining_count')}")
