"""Cross-check the crypto_model replica against a pasted live Pavlov scanner snapshot.
Independently recomputes priceGap / maStructure / rsi from displayed inputs, and verifies
the Total -> Time-adjusted -> UP% aggregation. MACD/S-R/Momentum sub-scores are taken as
displayed (their inputs aren't on screen). Edit the SNAP dict per paste and run."""
import crypto_model as m

# ---- paste the snapshot's values here ----
SNAP = dict(
    # displayed inputs
    price=60151.00, target=60048.93, minutes=1,
    ma5=60124, ema21=59862, rsi9=89.6, macd=139.39,
    # displayed sub-scores (their numbers)
    d_priceGap=0.250, d_ma=0.120, d_rsi=-0.070,
    d_macd=0.109, d_sr=0.041, d_mom=0.060,
    d_total=0.509, d_timeadj=0.916, d_up=91.2,
)

def chk(name, mine, theirs, tol=0.006):
    ok = abs(mine - theirs) <= tol
    print(f"  {'OK ' if ok else 'XX '} {name:14} mine={mine:+.3f}  pavlov={theirs:+.3f}"
          f"{'' if ok else '   <-- MISMATCH'}")
    return ok

s = SNAP
print(f"BTC {s['price']} vs target {s['target']}  ({s['minutes']}m left)")
print("-- independently recomputed --")
a = chk("priceGap", m.s_price_gap(s['price'], s['target'], s['minutes']), s['d_priceGap'])
b = chk("maStructure", m.s_ma(s['price'], s['target'], s['ma5'], s['ema21']), s['d_ma'])
c = chk("rsi", m.s_rsi(s['rsi9'], s['minutes']), s['d_rsi'])
print("-- aggregation (using their macd/sr/mom sub-scores) --")
total = s['d_priceGap'] + s['d_ma'] + s['d_rsi'] + s['d_macd'] + s['d_sr'] + s['d_mom']
gap_pct = abs(s['price'] - s['target']) / s['price'] * 100
ta = total * m.time_mult(s['minutes'], gap_pct)
up = m.probability(ta) * 100
d = chk("total", total, s['d_total'])
e = chk("time_adjusted", ta, s['d_timeadj'])
f = chk("UP%", up, s['d_up'], tol=0.2)
print(f"\n{'>>> MATCH — replica is faithful' if all([a,b,c,d,e,f]) else '>>> MISMATCH — investigate'}")
