"""DOOR 1 — sliced calibration curve. Is the price BIASED at the tails? READ-ONLY.

AUC measures discrimination (ranking), not calibration (bias). This tests whether
specific price buckets win MORE/LESS than priced — esp. the 1-10c longshots and
90-99c favorites. For every between-bucket across all cached events: yes_ask at
decision time, and whether it settled YES. Bin by ask. realized% - ask = the
mispricing. Sliced by price band, city, month. Fade EV uses real prices.
"""
from __future__ import annotations
import glob, json, statistics as st, math
from collections import defaultdict
import big_backtest as bb

CACHE = r"C:\Reports\PurpleSalmon\kalshi_history"
H = 12
BANDS = [(1,10),(10,20),(20,30),(30,40),(40,50),(50,60),(60,70),(70,80),(80,90),(90,99)]


def main():
    obs = []
    for f in glob.glob(CACHE + r"\*\*.json"):
        try: ev = json.load(open(f, encoding="utf-8"))
        except (json.JSONDecodeError, OSError): continue
        ms = ev["markets"]; ct = bb.close_ts(ms)
        if not ct: continue
        code = ev["event"].split("-")[-1]
        mon = next((k for k in ["MAR","APR","MAY","JUN"] if k in code), "?")
        for m in ms:
            if m.get("strike_type") != "between" or m.get("floor_strike") is None:
                continue
            a, b = bb.ask_bid_at(m.get("candles") or [], ct - H*3600)
            if a is None or not (0 < a < 100): continue
            obs.append({"ask": a, "bid": b, "yes": 1 if m.get("result")=="yes" else 0,
                        "city": ev.get("city"), "mon": mon})
    n = len(obs)
    print(f"Bucket-observations: {n} (ask {H}h pre-close, all between-buckets)\n")
    print(f"{'ask band':<10}{'N':>6}{'avg ask':>9}{'realized YES%':>15}{'bias(real-ask)':>16}")
    for lo, hi in BANDS:
        s = [o for o in obs if lo <= o["ask"] < hi]
        if len(s) < 10: continue
        ak = st.mean(o["ask"] for o in s); rz = 100*sum(o["yes"] for o in s)/len(s)
        se = math.sqrt((rz/100)*(1-rz/100)/len(s))*100
        flag = "  <-- TAIL MISPRICE" if abs(rz-ak) > 2*se and abs(rz-ak) > 3 else ""
        print(f"{lo}-{hi:<7}{len(s):>6}{ak:>9.0f}{rz:>14.0f}%{rz-ak:>+15.0f}{flag}")

    # The two tails as a fade trade at REAL prices (with maker vs taker fee sensitivity)
    print("\nTAIL TRADES at real prices:")
    longshots = [o for o in obs if 1 <= o["ask"] <= 10]
    favs = [o for o in obs if 90 <= o["ask"] <= 99]
    if longshots:
        rz = 100*sum(o["yes"] for o in longshots)/len(longshots)
        ev_buy = st.mean((100-o["ask"]) if o["yes"] else -o["ask"] for o in longshots)
        print(f"  BUY 1-10c longshots: N={len(longshots)} realized {rz:.1f}% (priced ~{st.mean(o['ask'] for o in longshots):.0f}%) "
              f"gross EV {ev_buy:+.2f}c")
    if favs:
        rz = 100*sum(o["yes"] for o in favs)/len(favs)
        # fade = buy NO at (100 - bid)
        fv = [o for o in favs if o["bid"] is not None and 0 < o["bid"] < 100]
        if fv:
            ev_fade = st.mean(((100-(100-o["bid"])) if o["yes"]==0 else -(100-o["bid"])) for o in fv)
            print(f"  90-99c favorites: N={len(favs)} realized {rz:.1f}% (priced ~{st.mean(o['ask'] for o in favs):.0f}%); "
                  f"FADE (buy NO at 100-bid) gross EV {ev_fade:+.2f}c (N={len(fv)})")

    # by-city tail bias (longshots)
    print("\n1-10c longshot realized YES% by city (looking for a fade-the-longshot edge):")
    g = defaultdict(list)
    for o in longshots: g[o["city"]].append(o)
    for c in sorted(g, key=lambda x: -len(g[x]))[:10]:
        s = g[c]
        if len(s) >= 10:
            print(f"   {c:<14} N={len(s):>3} priced {st.mean(o['ask'] for o in s):.0f}c realized {100*sum(o['yes'] for o in s)/len(s):.0f}%")


if __name__ == "__main__":
    main()
