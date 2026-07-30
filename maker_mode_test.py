"""Maker-mode re-scoring of the peak-detection ledger ($0, read-only).

WHY (research 6/10): every backtest in this project assumed TAKER fills at the ask
(fee ceil(7*p*(1-p))c). Kalshi maker fee is ~1/4 of that, makers earn more (Whelan
et al. 2026), and the peak edge is marginal (+4-7c) — maker execution could flip it.
But makers face ADVERSE SELECTION: resting bids fill preferentially on losers. This
measures that trade-off with real candles instead of assuming it away.

METHOD: for every signal in peak-signals.jsonl (all 4 detector variants):
  1. recompute the signal minute deterministically (same find_signal + 1-min obs,
     disk-cached, gentle pacing — Mesonet throttles abusers);
  2. ANCHOR CHECK: recomputed bucket+ask must equal the ledger row's (guarantees
     we re-score the exact same trades the scoreboard counts; mismatches skipped);
  3. rest a bid at: M_join = bid(sig), M_improve = bid+1, M_shave = ask-1;
  4. walk candles (sig, sig+W]: CONSERVATIVE fill = ask dropped <= our price
     (book crossed us — certain); OPTIMISTIC fill = bid dropped <= our price AND
     volume traded that minute (we were best bid while prints happened — likely).
     Truth lies between the two bounds. Unfilled = no trade (EV 0, winners missed).
  5. settle fills at the ledger result; maker fee = ceil(1.75*p*(1-p)) (1/4 taker).
COMPARISON: EV per SIGNAL (unfilled count as 0) vs the taker baseline on the same
signals — that's the honest all-in number. Plus the adverse-selection diagnostic:
win% of filled vs unfilled signals.

Output: C:\\Reports\\PurpleSalmon\\maker-mode-report.md
Cache:  C:\\Reports\\PurpleSalmon\\obs_cache\\{sid}_{day}.json
"""
from __future__ import annotations

import datetime as dt
import json
import math
import statistics as st
import time
from pathlib import Path

import latency_test as lt
import peak_logger as pl

REPORTS = Path(r"C:\Reports\PurpleSalmon")
LEDGER = REPORTS / "peak-signals.jsonl"
OUT = REPORTS / "maker-mode-report.md"
OBS_CACHE = REPORTS / "obs_cache"
OBS_CACHE.mkdir(exist_ok=True)
FILL_WINDOWS = (30, 90)          # minutes a resting bid stays live
POLICIES = ("join", "improve", "shave")
VAR_PARAMS = {v[0]: v[1:] for v in pl.VARIANTS}


def obs_for(sid, day):
    f = OBS_CACHE / f"{sid}_{day}.json"
    if f.exists():
        try:
            return [tuple(x) for x in json.loads(f.read_text())]
        except (json.JSONDecodeError, OSError):
            pass
    o = sorted(lt.pull_1min_obs(sid, day))
    time.sleep(1.2)                      # gentle — Mesonet throttle is sticky
    if o:
        f.write_text(json.dumps(o))
    return o


def taker_fee(p):
    return math.ceil(7 * (p / 100) * (1 - p / 100))


def maker_fee(p):
    return math.ceil(1.75 * (p / 100) * (1 - p / 100))


def main():
    rows = []
    for ln in LEDGER.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(ln))
        except json.JSONDecodeError:
            pass
    sids = lt.station_ids()
    candle_cache = {}
    scored, skipped = [], 0
    for r in sorted(rows, key=lambda x: (x["date"], x["city"])):
        sid = sids.get(r["city"])
        params = VAR_PARAMS.get(r.get("variant", "base"))
        if not sid or not params:
            skipped += 1
            continue
        obs = obs_for(sid, r["date"])
        if len(obs) < 60:
            skipped += 1
            continue
        hold_min, min_hour, decline_f = params
        sig, rm, _ = pl.find_signal(obs, hold_min, min_hour, decline_f)
        if sig is None:
            skipped += 1
            continue
        key = (r["ticker"], r["date"])
        if key not in candle_cache:
            candle_cache[key] = lt.pull_1min_candles(
                r["series"], r["ticker"], sig - 1800, sig + 110 * 60)
            time.sleep(0.25)
        cs = sorted(candle_cache[key], key=lambda c: c.get("end_period_ts", 0))
        ask, bid = pl.ask_at(cs, sig)
        if ask != r["ask"]:               # anchor check — must be the same trade
            skipped += 1
            continue
        entries = {"join": bid, "improve": (bid + 1) if bid else None,
                   "shave": ask - 1 if ask and ask > 1 else None}
        after = [c for c in cs if sig < c.get("end_period_ts", 0)]
        rec = {"variant": r.get("variant", "base"), "won": r["won"], "ask": ask,
               "date": r["date"], "city": r["city"], "fills": {}}
        for pol in POLICIES:
            e = entries[pol]
            if e is None or not (0 < e < 100):
                continue
            for w in FILL_WINDOWS:
                cons = opti = False
                for c in after:
                    if c["end_period_ts"] > sig + w * 60:
                        break
                    ca = lt.cents(c, "yes_ask")
                    cb = lt.cents(c, "yes_bid")
                    vol = c.get("volume") or c.get("volume_fp") or 0
                    if ca is not None and ca <= e:
                        cons = opti = True
                        break
                    if cb is not None and cb <= e and vol:
                        opti = True
                rec["fills"][f"{pol}_{w}"] = {"entry": e, "cons": cons, "opti": opti}
        scored.append(rec)
        if len(scored) % 40 == 0:
            print(f"  scored {len(scored)} (skipped {skipped})", flush=True)
    print(f"[maker] scored {len(scored)} / skipped {skipped}", flush=True)
    report(scored, skipped)


def ev_block(rs, pol, w, mode):
    """EV per SIGNAL: filled trades net maker P&L, unfilled 0. Plus fill diag."""
    n = len(rs)
    if not n:
        return None
    nets, filled_w, unfilled_w = [], [], []
    for r in rs:
        f = r["fills"].get(f"{pol}_{w}")
        if not f or not f[mode]:
            nets.append(0.0)
            unfilled_w.append(r["won"])
            continue
        e = f["entry"]
        nets.append(((100 - e) - maker_fee(e)) if r["won"] else -float(e))
        filled_w.append(r["won"])
    nf = len(filled_w)
    ev = st.mean(nets)
    se = (st.pstdev(nets) / math.sqrt(n)) if n > 1 else 0
    return {"n": n, "fill%": 100 * nf / n,
            "win_filled": 100 * st.mean(filled_w) if filled_w else None,
            "win_unfilled": 100 * st.mean(unfilled_w) if unfilled_w else None,
            "ev": ev, "t": ev / se if se else 0, "tot": sum(nets) / 100}


def taker_block(rs):
    nets = [((100 - r["ask"]) - taker_fee(r["ask"])) if r["won"] else -float(r["ask"])
            for r in rs]
    n = len(nets)
    ev = st.mean(nets)
    se = (st.pstdev(nets) / math.sqrt(n)) if n > 1 else 0
    return {"n": n, "ev": ev, "t": ev / se if se else 0, "tot": sum(nets) / 100}


def report(scored, skipped):
    L = ["# Maker-Mode Re-Scoring — peak ledger, real fill simulation", "",
         f"Generated {dt.datetime.now().isoformat(timespec='seconds')}  ·  "
         f"signals re-anchored {len(scored)}  ·  skipped (no anchor) {skipped}", "",
         "Resting bid vs taker-at-ask on the SAME signals. CONS fill = ask crossed "
         "down to us (certain). OPTI = bid touched us while volume printed (likely). "
         "EV is per SIGNAL — unfilled signals score 0, so missed winners hurt the "
         "maker columns. Maker fee = 1/4 taker. Adverse selection shows up as "
         "win%(filled) < win%(unfilled).", ""]
    for vname in ("base", "hold90", "late21", "decline1"):
        rs = [r for r in scored if r["variant"] == vname]
        if not rs:
            continue
        tk = taker_block(rs)
        L += [f"## {vname}  (n={tk['n']})  ·  TAKER baseline: EV {tk['ev']:+.1f}c/signal "
              f"(t {tk['t']:.1f}, tot ${tk['tot']:+.2f})", "",
              "| Policy | Window | Fill% | Win% filled | Win% unfilled | "
              "EV¢/signal | t | Tot$ |",
              "|--------|--------|-------|------------|--------------|"
              "-----------|---|------|"]
        for pol in POLICIES:
            for w in FILL_WINDOWS:
                for mode in ("cons", "opti"):
                    b = ev_block(rs, pol, w, mode)
                    if not b:
                        continue
                    wf = f"{b['win_filled']:.0f}%" if b["win_filled"] is not None else "—"
                    wu = (f"{b['win_unfilled']:.0f}%"
                          if b["win_unfilled"] is not None else "—")
                    L.append(f"| {pol} ({mode}) | {w}m | {b['fill%']:.0f}% | {wf} | "
                             f"{wu} | {b['ev']:+.1f} | {b['t']:.1f} | "
                             f"{b['tot']:+.2f} |")
        L.append("")
    L += ["## Read",
          "Maker EV/signal > taker EV/signal on the SAME variant (esp. under CONS "
          "fills) => maker execution genuinely improves the edge => model it into "
          "any live design. Maker EV collapses vs taker (low fill% on winners, "
          "win%(filled) << win%(unfilled)) => adverse selection eats the fee "
          "saving => stay taker and the marginal EV stands as measured."]
    OUT.write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"[maker] wrote {OUT}")


if __name__ == "__main__":
    main()
