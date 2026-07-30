"""Forward PAPER test of the Pavlov crypto 15-min BTC up/down strategy. READ-ONLY ($0).

Implements the published 7-step strategy exactly, with the bit-exact model replica
(crypto_model.py, validated against the live scanner):

  1/5. BE EARLY  -> only ENTER a fresh window with >= ENTRY_MIN_LEFT minutes left.
  2.   >=10c EDGE-> enter only if (model% on the winning side) - (its ask) >= EDGE_MIN.
  3.   SIZE      -> log SIZE contracts (per-contract EV is what matters).
  4.   LIMIT SELL-> target = current Pavlov% on the held side, RE-PEGGED each cycle;
                    a scalp "fills" the first cycle the held side's BID >= target.
  6/7. ONE TRADE -> one entry per window, no re-entry; else HOLD to settlement.

Each run (schedule ~every 30s): refresh CoinGecko BTC + the live KXBTC15M contract,
score the model, (a) settle/track entered windows, (b) maybe enter the active window,
write ledger + scoreboard. NEVER places real orders.

Model match note: priceGap/MA/RSI/aggregation are bit-exact vs the scanner. MACD/S-R/
momentum use standard TA on the same CoinGecko series (the scanner's exact indicator
internals aren't ported yet) -> the probability is faithful but may differ a hair from
the live site on those three components. Cross-checked against displayed indicators.
"""
from __future__ import annotations
import json, math, datetime as dt
from pathlib import Path
import requests

import pavlov_agent_settle as pas           # Kalshi public session/API
import crypto_model as cm

try:
    from paths import REPORTS
except Exception:
    REPORTS = Path(r"C:\Reports\PurpleSalmon")
LEDGER = REPORTS / "crypto-pavlov-paper.jsonl"
SCORE = REPORTS / "crypto-pavlov-scoreboard.md"

ASSETS = [                       # run the same model+variants on each 15-min up/down market
    {"name": "BTC", "cg": "bitcoin", "series": "KXBTC15M", "vol_pct": 0.015},  # scanner-exact (= BTC realized)
    {"name": "ETH", "cg": "ethereum", "series": "KXETH15M"},  # vol_pct auto-calibrated from realized
]
ENTRY_MIN_LEFT = 11          # "get in before the 11-minute mark" (user's step 5)
# Scanner's EXACT recommendation gates (Moderate strategy). A real signal = the scanner
# would show YES_ABOVE/YES_BELOW: gap% >= 0.05 (not TOO_CLOSE), |edge| >= MIN_EDGE, AND the
# model's favored side > CONF_GATE%. edge = model_UP% - Kalshi_UP% (Kalshi% ~ the yes ask).
MIN_EDGE = 5                 # minEdgeForRecommendation: bundle has AGG 3 / MOD 5 / CONS 8
CONF_GATE = 60              # favored-side prob must exceed this to recommend
CUT_MIN = 3                 # "get out and go away": if the scalp hasn't filled with <=3m left,
                            # cut at the current bid instead of riding the binary to a full loss

# Variants run in parallel on the SAME live windows ($0 paper = no capital contention), to see
# which gating/exit actually makes money. Isolates: edge threshold (3/5/8/10), the 60% confidence
# gate (mod_noconf), and scalp-vs-hold (mod_hold tests whether the limit-sell helps or is a TP trap).
VARIANTS = [
    {"name": "mod_scalp",   "min_edge": 5,  "conf": 60, "exit": "scalp"},   # canonical Moderate
    {"name": "mod_hold",    "min_edge": 5,  "conf": 60, "exit": "hold"},    # same signals, hold to settle
    {"name": "agg_scalp",   "min_edge": 3,  "conf": 60, "exit": "scalp"},   # Aggressive: more signals
    {"name": "cons_scalp",  "min_edge": 8,  "conf": 60, "exit": "scalp"},   # Conservative: fewer/stronger
    {"name": "doc10_scalp", "min_edge": 10, "conf": 60, "exit": "scalp"},   # the doc's literal 10c rule
    {"name": "mod_noconf",  "min_edge": 5,  "conf": 0,  "exit": "scalp"},   # drop the 60% confidence gate
    {"name": "mod_maker",   "min_edge": 5,  "conf": 60, "exit": "scalp", "entry": "maker"},  # rest the buy too (fee-free, fill risk)
    {"name": "user_method", "min_edge": 5,  "conf": 60, "exit": "scalp", "entry": "maker", "cut": True},  # maker both legs + cut losses ("get out")
    {"name": "mod_cut",     "min_edge": 5,  "conf": 60, "exit": "scalp", "cut": True},  # taker entry + cut (isolates the cut)
    {"name": "aggr_cut",    "min_edge": 5,  "conf": 60, "exit": "scalp", "entry": "maker", "cut": True, "stop": 5},  # cut the instant it's 5c against you
]


def decide(up_pct, kalshi_up, gap_pct, v):
    """The scanner's recommendation with this variant's thresholds -> (decision, edge_pts)."""
    edge = up_pct - kalshi_up
    if kalshi_up is None or kalshi_up <= 1 or kalshi_up >= 99:   # bundle f$(): no room to profit
        return "NO_TRADE", edge
    if gap_pct < 0.05:
        return "TOO_CLOSE", edge
    if abs(edge) < v["min_edge"]:
        return "NO_TRADE", edge
    if edge > v["min_edge"] and up_pct > v["conf"]:
        return "YES_ABOVE", edge
    if edge < -v["min_edge"] and (100 - up_pct) > v["conf"]:
        return "YES_BELOW", edge
    return "NO_TRADE", edge
SIZE = 100                   # working size (per-contract EV is the verdict)
FEE_RATE = 0.07              # Kalshi fee = ceil(FEE_RATE * P * (1-P)) cents/contract
CG = "https://api.coingecko.com/api/v3/coins/{cg}/market_chart"

_S = pas._session
_API = pas.API


PAYOUT = 99                  # Kalshi 15-min BTC/ETH contracts resolve at 99c, not 100c
MAKER_MULT = 0.0             # resting limit orders avoid fees on Kalshi (Whelan; news.kalshi.com)


def _fee(price_c: float, maker: bool = False) -> int:
    """Kalshi quadratic fee in cents. Taker (cross the book at the ask) pays full; a resting
    limit order (maker) is ~fee-free per Kalshi (sometimes a rebate). fee_type=quadratic confirmed."""
    if maker:
        return 0
    p = price_c / 100.0
    return math.ceil(FEE_RATE * p * (1 - p) * 100)


# ---------------- data ----------------
def price_series(cg_id):
    """CoinGecko ~2h price series for a coin -> list of closes (oldest..newest)."""
    # Match the scanner's exact window (days=0.083 ~ 2h ~ 25 pts). Candle close = price point.
    r = requests.get(CG.format(cg=cg_id), params={"vs_currency": "usd", "days": "0.083"}, timeout=20)
    if r.status_code != 200:
        return []
    return [p[1] for p in (r.json().get("prices") or [])]


# --- exact ports of the scanner's TA helpers (bundle: ZH=SMA, Du=EMA, khe=RSI) ---
def _sma(xs, t):                                 # ZH: last price if len<t, else mean(last t)
    if not xs:
        return 0.0
    return xs[-1] if len(xs) < t else sum(xs[-t:]) / t


def _ema(xs, t):                                 # Du: SMA-seeded; returns last price if len<t
    if len(xs) < t:
        return xs[-1] if xs else 0.0
    k = 2 / (t + 1)
    r = sum(xs[:t]) / t                          # seed = SMA of FIRST t points
    for i in range(t, len(xs)):
        r = (xs[i] - r) * k + r
    return r


def _rsi(xs, n=9):                               # khe: simple-avg gains/losses over last n
    if len(xs) < n + 1:
        return 50.0
    g = l = 0.0
    for a in range(len(xs) - n, len(xs)):
        d = xs[a] - xs[a - 1]
        if d > 0:
            g += d
        else:
            l += abs(d)
    i, s = g / n, l / n
    return 100.0 if s == 0 else 100 - 100 / (1 + i / s)


def _macd(xs):                                   # value = ema12-ema26; signal = ema9 of the line
    if len(xs) < 2:
        return 0.0, 0.0
    val = _ema(xs, 12) - _ema(xs, 26)
    line = [_ema(xs[:j], 12) - _ema(xs[:j], 26) for j in range(1, len(xs) + 1)]
    return val, _ema(line, 9)


def indicators(closes):
    ma5 = _sma(closes, 5)
    ema21 = _ema(closes, 21)
    rsi9 = _rsi(closes, 9)
    macd_v, macd_sig = _macd(closes)
    cand = ["up" if closes[i] > closes[i - 1] else "down" for i in range(1, len(closes))][-10:]
    lo, hi = min(closes[-12:]), max(closes[-12:])
    return dict(ma5=ma5, ema21=ema21, rsi9=rsi9, macd_v=macd_v, macd_sig=macd_sig,
                candles=cand, supports=[lo], resistances=[hi])


def active_contract(series):
    r = _S.get(f"{_API}/markets", params={"series_ticker": series, "status": "open", "limit": 5}, timeout=20)
    mk = (r.json().get("markets") if r.status_code == 200 else None) or []
    mk = [m for m in mk if m.get("status") == "active" and m.get("floor_strike") is not None
          and m.get("close_time")]
    return mk[0] if mk else None


def _cents(dollars):
    try:
        return round(float(dollars) * 100)
    except (TypeError, ValueError):
        return None


def settle_result(ticker):
    r = _S.get(f"{_API}/markets/{ticker}", timeout=15)
    if r.status_code != 200:
        return None
    res = (r.json().get("market") or {}).get("result")
    return res if res in ("yes", "no") else None


# ---------------- ledger ----------------
def load():
    if not LEDGER.exists():
        return []
    out = []
    for ln in LEDGER.read_text(encoding="utf-8").splitlines():
        if ln.strip():
            try:
                out.append(json.loads(ln))
            except json.JSONDecodeError:
                pass
    return out


def save(rows):
    with LEDGER.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")


def _settle_closed(rows, now):
    for r in rows:
        if r.get("settled"):
            continue
        if now < dt.datetime.fromisoformat(r["close_time"].replace("Z", "+00:00")):
            continue
        if not r.get("entered"):
            if r.get("pending"):     # maker limit-buy that never filled = missed signal (no trade)
                r.update(settled=True, pending=False, exit_type="missed", gross_cents=0, net_cents=0)
                print(f"[crypto]   [{r.get('asset')}/{r['variant']}] MAKER-ENTRY MISSED (no fill)")
            continue
        res = settle_result(r["ticker"])
        if res is None:
            continue
        entry, side = r["entry_price"], r["side"]
        entry_fee = _fee(entry, maker=r.get("entry_maker", False))   # maker entry = 1/4 fee
        if r.get("scalp_filled"):
            gross = r["scalp_fill_price"] - entry
            net = gross - entry_fee - _fee(r["scalp_fill_price"], maker=True)    # maker sell
            r["exit_type"] = "scalp"
        else:
            won = (side == "yes" and res == "yes") or (side == "no" and res == "no")
            gross = (PAYOUT - entry) if won else -entry
            net = gross - entry_fee                                             # settlement is fee-free
            r["exit_type"], r["won"] = "settle", won
        r.update(result=res, gross_cents=round(gross, 2), net_cents=round(net, 2), settled=True)
        print(f"[crypto]   [{r.get('asset')}/{r['variant']}] SETTLED {r['exit_type']} -> {r['net_cents']:+}c")


def process_asset(A, rows, by_key, now):
    closes = price_series(A["cg"])
    if len(closes) < 22:
        print(f"[crypto] {A['name']}: insufficient data"); return
    price = closes[-1]
    ind = indicators(closes)
    m = active_contract(A["series"])
    if not m:
        print(f"[crypto] {A['name']}: no active {A['series']} contract"); return
    tkr = m["ticker"]
    target = float(m["floor_strike"])
    mins = (dt.datetime.fromisoformat(m["close_time"].replace("Z", "+00:00")) - now).total_seconds() / 60.0
    ya, yb = _cents(m.get("yes_ask_dollars")), _cents(m.get("yes_bid_dollars"))
    yes_ask = ya if ya is not None else m.get("yes_ask")   # NOT `or` — 0c is a valid price
    yes_bid = yb if yb is not None else m.get("yes_bid")
    if yes_ask is None or yes_bid is None:
        print(f"[crypto] {A['name']} {tkr} no quote"); return

    # priceGap volatility constant: BTC pinned to the scanner's 0.015%; ETH auto-calibrated
    # from its own realized per-minute vol (the BTC constant underestimates ETH ~37% -> bad signals).
    vol_pct = A.get("vol_pct")
    if vol_pct is None:
        rets = [abs(closes[i] - closes[i - 1]) / closes[i - 1] for i in range(1, len(closes))]
        vol_pct = max(0.005, min(0.1, (sum(rets) / len(rets)) / 5 * 100)) if rets else 0.015
    sc = cm.score(price, target, max(mins, 0.1), ind["ma5"], ind["ema21"], ind["rsi9"],
                  ind["macd_v"], ind["macd_sig"], ind["supports"], ind["resistances"],
                  ind["candles"], vol_pct=vol_pct)
    p_up = sc["p_up"] / 100.0
    up_pct = sc["p_up"]
    gap_pct = abs(price - target) / price * 100
    print(f"[crypto] {A['name']} {tkr} {mins:.1f}m  {price:.1f} vs {target:.1f}  "
          f"UP {up_pct:.1f}%  ask {yes_ask}/{yes_bid}  vol{vol_pct:.3f}%")

    # (a) track entered scalp windows on this contract: re-peg target, check fill
    for r in rows:
        if not (r.get("entered") and not r.get("settled") and r.get("exit") == "scalp"
                and r["ticker"] == tkr):
            continue
        if r["side"] == "yes":
            tgt, held_bid = round(p_up * 100), yes_bid
        else:
            tgt, held_bid = round((1 - p_up) * 100), 100 - yes_ask
        r["target_sell"] = tgt
        r["max_held_bid"] = max(r.get("max_held_bid", 0), held_bid)
        entry = r.get("entry_price")

        def _do_cut(kind):                           # bail at the current bid (TAKER sell)
            gross = held_bid - entry
            net = gross - _fee(entry, maker=r.get("entry_maker", False)) - _fee(held_bid)
            r.update(settled=True, exit_type=kind, result=kind,
                     gross_cents=round(gross, 2), net_cents=round(net, 2),
                     exit_ts=now.isoformat(timespec="seconds"))
            print(f"[crypto]   [{A['name']}/{r['variant']}] {kind.upper()} {r['side']} @ {held_bid}c (entry {entry}c)")

        if not r.get("scalp_filled") and held_bid >= tgt:
            r.update(scalp_filled=True, scalp_fill_price=tgt, exit_ts=now.isoformat(timespec="seconds"))
            print(f"[crypto]   [{A['name']}/{r['variant']}] SCALP FILLED {r['side']} @ {tgt}c")
        elif (r.get("stop") and not r.get("scalp_filled") and held_bid is not None
              and entry is not None and held_bid <= entry - r["stop"]):
            _do_cut("stop")                          # aggressive: 5c against -> get out now
        elif (r.get("cut") and not r.get("scalp_filled") and mins <= CUT_MIN
              and held_bid is not None and entry is not None):
            _do_cut("cut")                           # time-based: <=3m left, don't ride to settle

    # (a2) track PENDING maker-entry limit buys: fill if the side's ask drops to our resting bid
    for r in rows:
        if not (r.get("pending") and not r.get("entered") and not r.get("settled")
                and r["ticker"] == tkr):
            continue
        cur_ask = yes_ask if r["side"] == "yes" else 100 - yes_bid   # ask of the side we're buying
        if cur_ask <= r["limit_buy"]:
            r.update(entered=True, pending=False, entry_price=r["limit_buy"], entry_maker=True,
                     entry_ts=now.isoformat(timespec="seconds"), entry_minutes=round(mins, 1),
                     entry_px=round(price, 2), max_held_bid=0, scalp_filled=False,
                     target_sell=round((p_up if r["side"] == "yes" else 1 - p_up) * 100))
            print(f"[crypto]   [{A['name']}/{r['variant']}] MAKER-ENTRY FILLED {r['side']} @ {r['limit_buy']}c")

    # (b) per-variant: maybe signal/enter the active window
    for v in VARIANTS:
        key = (A["name"], v["name"], tkr)
        rec = by_key.get(key)
        if rec is None:
            rec = {"asset": A["name"], "variant": v["name"], "exit": v["exit"], "ticker": tkr,
                   "target": target, "open_time": m.get("open_time"), "close_time": m["close_time"],
                   "cut": v.get("cut", False), "stop": v.get("stop"), "entered": False, "settled": False}
            rows.append(rec)
            by_key[key] = rec
        if rec.get("entered") or rec.get("settled") or rec.get("pending") or mins < ENTRY_MIN_LEFT:
            continue
        dec, edge = decide(up_pct, yes_ask, gap_pct, v)
        if dec not in ("YES_ABOVE", "YES_BELOW"):
            continue
        if dec == "YES_ABOVE":
            side, ask, bid, e = "yes", yes_ask, yes_bid, edge
        else:
            side, ask, bid, e = "no", 100 - yes_bid, 100 - yes_ask, -edge
        base = dict(side=side, entry_prob=round(p_up, 4), entry_edge=round(e / 100.0, 4), decision=dec)
        if v.get("entry") == "maker":
            rec.update(pending=True, limit_buy=bid, signal_ts=now.isoformat(timespec="seconds"),
                       signal_minutes=round(mins, 1), entry_px=round(price, 2), **base)
            print(f"[crypto]   [{A['name']}/{v['name']}] PENDING maker buy {side} @ {bid}c "
                  f"(ask {ask}) edge {e:+.1f} ({mins:.1f}m)")
        else:
            rec.update(entered=True, entry_price=ask, entry_maker=False,
                       entry_minutes=round(mins, 1), entry_px=round(price, 2),
                       entry_ts=now.isoformat(timespec="seconds"),
                       target_sell=round((p_up if side == "yes" else 1 - p_up) * 100),
                       max_held_bid=0, scalp_filled=False, **base)
            print(f"[crypto]   [{A['name']}/{v['name']}] ENTER {dec} {side} @ {ask}c edge {e:+.1f} "
                  f"UP {up_pct:.1f}% gap {gap_pct:.3f}% ({mins:.1f}m)")


def main():
    now = dt.datetime.now(dt.timezone.utc)
    rows = load()
    by_key = {(r.get("asset"), r.get("variant"), r["ticker"]): r for r in rows}
    _settle_closed(rows, now)
    for A in ASSETS:
        try:
            process_asset(A, rows, by_key, now)
        except Exception as e:
            print(f"[crypto] {A['name']} error: {e}")
    save(rows)
    _scoreboard(rows)
    return 0


def variant_stats(rows, name, asset=None):
    vr = [r for r in rows if r.get("variant") == name and (asset is None or r.get("asset") == asset)]
    trades = [r for r in vr if r.get("settled") and r.get("exit_type") != "missed"]
    missed = sum(1 for r in vr if r.get("exit_type") == "missed")
    if not trades:
        return dict(entered=0, settled=0, missed=missed)
    n = len(trades)
    nets = [r["net_cents"] for r in trades]
    gross = [r.get("gross_cents", r["net_cents"]) for r in trades]
    scalps = [r for r in trades if r.get("exit_type") == "scalp"]
    wins = sum(1 for r in trades if r["net_cents"] > 0)   # any profitable exit (scalp/settle/cut)
    return dict(entered=n, settled=n, missed=missed,
                fill=(100 * n / (n + missed) if (n + missed) else 100),
                ev=sum(nets) / n, gross=sum(gross) / n, win=100 * wins / n,
                scalp=100 * len(scalps) / n, tot=sum(nets) / 100)


def _scoreboard(rows):
    total_settled = sum(1 for r in rows if r.get("settled") and r.get("exit_type") != "missed")
    n_ent = sum(1 for r in rows if r.get("entered"))
    L = ["# Crypto Pavlov — variant test (BTC + ETH, forward $0)", "",
         f"_Generated {dt.datetime.now().isoformat(timespec='seconds')} · "
         f"{total_settled} trades total{' · still noise (<20)' if total_settled < 20 else ''}_", "",
         "`mod_scalp` = the actual scanner (Moderate). Sorted by net EV; only traded variants shown."]
    for A in ASSETS:
        rows_v = [(v, variant_stats(rows, v["name"], A["name"])) for v in VARIANTS]
        traded = sorted([(v, s) for v, s in rows_v if s.get("settled")], key=lambda x: -x[1]["ev"])
        untraded = [v["name"] for v, s in rows_v if not s.get("settled")]
        L += ["", f"## {A['name']}"]
        if traded:
            bv, bs = traded[0]
            tag = "" if bs["ev"] > 0 else "  _(best-of-bad)_"
            L += [f"🏆 **{bv['name']}** — net {bs['ev']:+.1f}¢ · gross {bs['gross']:+.1f}¢ · N={bs['settled']}{tag}",
                  "",
                  "| Variant | edge | conf | exit | N | scalp% | win% | gross¢ | net¢ | total$ |",
                  "|---------|:----:|:----:|------|:-:|:------:|:----:|:------:|:----:|:------:|"]
            for v, s in traded:
                L.append(f"| {v['name']} | {v['min_edge']} | {v['conf']} | {v['exit']} | {s['settled']} | "
                         f"{s['scalp']:.0f} | {s['win']:.0f} | {s['gross']:+.1f} | {s['ev']:+.1f} | {s['tot']:+.2f} |")
        else:
            L.append("_no trades yet_")
        if untraded:
            L.append(f"\n_waiting (no trades yet): {', '.join(untraded)}_")
        ms = variant_stats(rows, "mod_maker", A["name"])
        if ms.get("settled") or ms.get("missed"):
            L.append(f"_mod_maker entry-fill {ms.get('fill', 100):.0f}% — "
                     f"{ms.get('settled', 0)} filled / {ms.get('missed', 0)} missed limit-buys_")
    st_all = sorted([r for r in rows if r.get("settled")], key=lambda x: x.get("entry_ts", ""))[-20:]
    if st_all:
        L += ["", "## Recent settled", "", "| Asset | Variant | Side | Entry | Exit | Net¢ |",
              "|-------|---------|------|-------|------|------|"]
        for r in st_all:
            L.append(f"| {r.get('asset')} | {r['variant']} | {r['side']} | "
                     f"{r.get('entry_price')} | {r.get('exit_type')} | {r['net_cents']:+} |")
    SCORE.write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"[crypto] {len(VARIANTS)} variants · entered {n_ent} · settled {total_settled} -> {SCORE}")


if __name__ == "__main__":
    import sys
    sys.exit(main())
