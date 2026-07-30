"""Faithful Python replica of Pavlov Lab's crypto BTC up/down model, reverse-engineered
from the site JS bundle (functions Phe/Ohe/Mhe/$he/Rhe/Ihe/Dhe + prob map). READ-ONLY.

Score = weighted sum of 6 TA sub-scores -> time-adjusted -> probability.
Weights: priceGap .25 maStructure .20 rsi .17 macd .13 supportResistance .17 candleMomentum .08
"""
from __future__ import annotations

W = dict(priceGap=.25, maStructure=.20, rsi=.17, macd=.13, supportResistance=.17, candleMomentum=.08)


def _clamp(x, lo, hi):
    return max(lo, min(hi, x))


def s_price_gap(price, target, minutes, vol_pct=0.015):       # Phe (vol_pct = per-min %, BTC scanner = 0.015)
    s = vol_pct / 100 * minutes * price
    if s == 0:
        return 0.0
    return _clamp((price - target) / s, -1, 1) * W["priceGap"]


def s_ma(price, target, ma5, ema21):                          # Ohe
    i = 0.0
    i += .25 if price > ma5 else -.25
    i += .25 if price > ema21 else -.25
    i += .25 if ma5 > ema21 else -.25
    if price > target:
        if ma5 < target and ema21 < target:
            i += .25
        elif ma5 > target or ema21 > target:
            i -= .15
    else:
        if ma5 > target and ema21 > target:
            i -= .25
        elif ma5 < price and ema21 < price:
            i += .15
    return i * W["maStructure"]


def s_rsi(rsi, minutes):                                      # Mhe
    if rsi > 70:
        n = -.5 - (rsi - 70) / 30 * .5
        if minutes <= 5:
            n *= .5
    elif rsi < 30:
        n = .5 + (30 - rsi) / 30 * .5
        if minutes <= 3:
            n *= .3
        elif minutes <= 7:
            n *= .6
    elif rsi > 50:
        n = (rsi - 50) / 50 * .5
    else:
        n = -((50 - rsi) / 50 * .5)
    return n * W["rsi"]


def s_macd(macd_value, macd_signal, price):                  # $he
    r = .5 if macd_value > macd_signal else -.5
    diff = macd_value - macd_signal
    s = price * 5e-4
    o = min(abs(diff) / s, 1) if s else 0
    r += o * .5 if diff > 0 else -o * .5
    return r * W["macd"]


def s_support_resistance(price, target, supports, resistances, rejection=None):  # Rhe
    rejection = rejection or {}
    s = 0.0
    near = .003
    for a in supports:
        u = min((rejection.get(a, 1)) * .2, .8)
        if abs(target - a) / a < near:
            s -= .6 * u
        elif target > a > price:
            s -= .4 * u
        elif a > target:
            s -= .1 * u
    for a in resistances:
        u = min((rejection.get(a, 1)) * .2, .8)
        if price > a > target:
            s += .5 * u
        elif abs(price - a) / a < near:
            s += .3 * u
    return _clamp(s, -1, 1) * W["supportResistance"]


def s_momentum(recent_candles):                              # Ihe ("up"/"down" list, oldest->newest)
    if not recent_candles:
        return 0.0
    t = n = 0.0
    for s, c in enumerate(reversed(recent_candles)):
        o = s + 1
        t += (1 if c == "up" else -1) * o
        n += o
    return (t / n) * W["candleMomentum"]


def time_mult(minutes, gap_pct):                             # Dhe(p, k); k = |price-target|/price*100
    if minutes <= 2:
        n = 1.8
    elif minutes <= 5:
        n = 1.5
    elif minutes <= 10:
        n = 1.2
    elif minutes <= 15:
        n = 1.0
    else:
        n = .85
    if gap_pct < .05:
        n *= .6
    elif gap_pct > .5 and minutes <= 5:
        n *= 1.3
    return n


def probability(time_adjusted):
    # N = 50 + E*45, clamped 3..97 (percent). Validated: 0.392->67.6%, 0.817->86.7%.
    return _clamp(50 + time_adjusted * 45, 3, 97) / 100.0


def score(price, target, minutes, ma5, ema21, rsi9, macd_value, macd_signal,
          supports, resistances, recent_candles, rejection=None, vol_pct=0.015):
    parts = {
        "priceGap": s_price_gap(price, target, minutes, vol_pct),
        "maStructure": s_ma(price, target, ma5, ema21),
        "rsi": s_rsi(rsi9, minutes),
        "macd": s_macd(macd_value, macd_signal, price),
        "supportResistance": s_support_resistance(price, target, supports, resistances, rejection),
        "candleMomentum": s_momentum(recent_candles),
    }
    raw = round(sum(parts.values()), 3)
    gap_pct = abs(price - target) / price * 100      # Dhe's 2nd arg (k)
    ta = round(raw * time_mult(minutes, gap_pct), 3)
    p_up = probability(ta)
    return {"parts": {k: round(v, 3) for k, v in parts.items()}, "total": raw,
            "time_adjusted": ta, "p_up": round(p_up * 100, 1), "p_down": round((1 - p_up) * 100, 1)}


if __name__ == "__main__":
    # Validate against pasted snapshot #2 (5m left): expected total 0.544, ta 0.817, p_up 86.7%.
    # priceGap/maStructure/rsi are computed from raw inputs; macd_signal + S/R + momentum are
    # back-solved from the published sub-scores to confirm aggregation/time/prob exactly.
    r = score(price=60116.78, target=60028.53, minutes=5, ma5=60056, ema21=59952,
              rsi9=80.2, macd_value=54.24, macd_signal=49.6,
              supports=[], resistances=[], recent_candles=[])
    print("computed priceGap/ma/rsi:", {k: r["parts"][k] for k in ("priceGap", "maStructure", "rsi")})
    print("expected:                 {'priceGap': 0.25, 'maStructure': 0.12, 'rsi': -0.057}")
    # plug published S/R(0.143)+momentum(0.013)+macd(0.075) to verify total/prob:
    total = 0.250 + 0.120 - 0.057 + 0.075 + 0.143 + 0.013
    gap_pct = abs(60116.78 - 60028.53) / 60116.78 * 100
    ta = total * time_mult(5, gap_pct)
    print(f"aggregate check -> total {total:.3f} (exp 0.544), ta {ta:.3f} (exp 0.817), "
          f"p_up {probability(ta)*100:.1f}% (exp 86.7%)")
