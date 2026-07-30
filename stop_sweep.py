"""Proper stop-loss / take-profit sweep. READ-ONLY.

Earlier I only tested stops at 10-15c (near-dead) — too narrow. This sweeps the full
range: absolute stops, stops relative to entry, and take-profits, on a high-N base
(buy the market favorite bucket ~12h pre-close, walk the intraday bid path to exit).
Question: does ANY exit rule beat hold-to-settle?
"""

from __future__ import annotations

import glob
import json
import statistics as st

import big_backtest as bb

CACHE = r"C:\Reports\PurpleSalmon\kalshi_history"
H = 12


def trades():
    """Yield (entry_ask, win, bid_path) for the favorite bucket each event."""
    for f in glob.glob(CACHE + r"\*\*.json"):
        try:
            ev = json.load(open(f, encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        ms = [m for m in ev["markets"] if m.get("strike_type") == "between"
              and m.get("floor_strike") is not None]
        ct = bb.close_ts(ev["markets"])
        if ct is None or len(ms) < 3:
            continue
        target = ct - H * 3600
        best = None
        for m in ms:
            a, _ = bb.ask_bid_at(m.get("candles") or [], target)
            if a is not None and 0 < a < 100 and (best is None or a > best[1]):
                best = (m, a)
        if best is None:
            continue
        fav, entry = best
        # bid path after entry
        path = []
        for c in sorted(fav.get("candles") or [], key=lambda c: c.get("end_period_ts") or 0):
            t = c.get("end_period_ts")
            if t is None or t <= target:
                continue
            b = bb._cents(c, "yes_bid")
            if b is not None:
                path.append(b)
        yield entry, (fav.get("result") == "yes"), path


def exit_net(entry, win, path, rule):
    """rule -> exit value (cents) applying the rule along the bid path."""
    settle = 100 if win else 0
    kind, lvl = rule
    if kind == "hold":
        ex = settle
    elif kind == "stop_abs":
        ex = settle
        for b in path:
            if b <= lvl:
                ex = b; break
    elif kind == "stop_rel":
        ex = settle
        for b in path:
            if b <= entry - lvl:
                ex = b; break
    elif kind == "tp":
        ex = settle
        for b in path:
            if b >= lvl:
                ex = b; break
    exited = ex is not settle
    return ex - entry - bb.fee_cents(entry) - (bb.fee_cents(ex) if exited else 0)


def main():
    data = list(trades())
    rules = [("hold", 0),
             ("stop_abs", 15), ("stop_abs", 25), ("stop_abs", 35), ("stop_abs", 45),
             ("stop_rel", 2), ("stop_rel", 3), ("stop_rel", 5), ("stop_rel", 7),
             ("stop_rel", 10), ("stop_rel", 15), ("stop_rel", 20), ("stop_rel", 30),
             ("tp", 75), ("tp", 85), ("tp", 92)]
    L = ["# Stop-Loss / Take-Profit Sweep (favorite bucket, N=%d)" % len(data), ""]
    L.append("Buy favorite ~12h pre-close, exit per rule along intraday bid path. "
             "stop_abs N = sell if bid<=N. stop_rel N = sell if bid<=entry−N. tp N = sell if bid>=N.")
    L.append("")
    L.append("| Exit rule | Net EV ¢/contract | vs hold |")
    L.append("|-----------|-------------------|---------|")
    hold_ev = st.mean(exit_net(*d, ("hold", 0)) for d in data)
    for r in rules:
        ev = st.mean(exit_net(*d, r) for d in data)
        name = "hold" if r[0] == "hold" else f"{r[0]} {r[1]}"
        L.append(f"| {name} | {ev:+.1f} | {ev-hold_ev:+.1f} |")
    L.append("")
    L.append("If NO row beats 'hold', stops/TP can't add edge here — confirmed across "
             "the full level range, not just 10-15c.")
    out = r"C:\Reports\PurpleSalmon\stop-sweep-report.md"
    open(out, "w", encoding="utf-8").write("\n".join(L))
    print("\n".join(L).replace("¢", "c").replace("−", "-").encode("ascii", "replace").decode())
    print(f"\nWrote {out}")


if __name__ == "__main__":
    main()
