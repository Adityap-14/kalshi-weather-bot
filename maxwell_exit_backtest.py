"""Backtest Maxwell's OWN exit logic vs hold-to-settle. READ-ONLY.

His picks carry exit_trigger like 'EXIT 67F upper leg or 14:00 CDT': exit the box
when the live station temp reaches the trigger temp, else bail at the time cutoff.

Sim per APPROVED box:
  entry  = box ask (both legs) at morning (~close-14h) from candle cache.
  exit   = first time the station (METAR) hits the trigger temp, OR the time
           cutoff; sell the box at its bid then. If neither, hold to settle.
  hold   = 100 if the box's high settled in either leg, else 0.
Compare avg net (his exit) vs avg net (hold) on the SAME priceable set.

Data: kalshi_history candle cache (leg prices+settlement) + metar cache (station temps).
"""
from __future__ import annotations

import glob
import json
import os
import re
import statistics as st
from datetime import datetime, timezone

import big_backtest as bb
import big_maxwell_backtest as bm

REPORTS = r"C:\Reports\PurpleSalmon"
METAR = r"C:\Reports\PurpleSalmon\metar"
CDT_OFFSET = 5 * 3600  # CDT = UTC-5 (Pavlov states all triggers in CDT)


def load_metar():
    out = {}
    for f in glob.glob(os.path.join(METAR, "*.json")):
        try:
            d = json.load(open(f, encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        out[d.get("city")] = sorted(d.get("obs") or [])
    return out


def parse_exit(s: str):
    """-> (trigger_temp_f or None, cutoff_hhmm or None)."""
    if not s:
        return None, None
    t = re.search(r"(\d+)\s*F", s)
    temp = int(t.group(1)) if t else None
    c = re.search(r"(\d{1,2}):(\d{2})", s)
    cutoff = (int(c.group(1)), int(c.group(2))) if c else None
    return temp, cutoff


def temp_trigger_ts(obs, day_lo, day_hi, temp):
    if temp is None:
        return None
    for ts, tf in obs:
        if ts < day_lo or ts > day_hi:
            continue
        if tf >= temp:
            return ts
    return None


def box_price(leg1, leg2, ts, side):
    """side 'ask' (buy) or 'bid' (sell). Sum both legs; None if either missing."""
    a1, b1 = bb.ask_bid_at(leg1.get("candles") or [], ts)
    a2, b2 = bb.ask_bid_at(leg2.get("candles") or [], ts)
    v1 = a1 if side == "ask" else b1
    v2 = a2 if side == "ask" else b2
    if v1 is None or v2 is None:
        return None
    return v1 + v2


def main():
    metar = load_metar()
    his, hold = [], []
    exited_temp = exited_time = held = 0
    for folder in sorted(glob.glob(os.path.join(REPORTS, "2026-*"))):
        name = os.path.basename(folder)
        code = bm.datecode(name)
        if not code:
            continue
        try:
            d = datetime.strptime(name, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        ext_p = os.path.join(folder, "pdf-extraction-cache.json")
        if not os.path.exists(ext_p):
            continue
        try:
            ext = json.load(open(ext_p, encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        day_lo = int(d.timestamp())
        day_hi = day_lo + 86400
        for p in (ext.get("extraction") or {}).get("analyzed_positions") or []:
            if p.get("pdf_status") != "APPROVED":
                continue
            city = p.get("city")
            series = bm.CITY_SERIES.get(city)
            if not series:
                continue
            ev = bm.load_event(series, code)
            if not ev:
                continue
            ms = ev["markets"]
            leg1 = bm.match_leg(ms, p.get("momentum_primary_leg_floor_f"),
                                p.get("momentum_primary_leg_ceiling_f"))
            leg2 = bm.match_leg(ms, p.get("momentum_alt_leg_floor_f"),
                                p.get("momentum_alt_leg_ceiling_f"))
            if not leg1 or not leg2:
                continue
            ct = bb.close_ts(ms)
            if not ct:
                continue
            entry = box_price(leg1, leg2, ct - 14 * 3600, "ask")
            if entry is None or entry <= 0 or entry >= 100:
                continue
            hit = (leg1.get("result") == "yes") or (leg2.get("result") == "yes")
            hold_net = (100 if hit else 0) - entry

            temp, cutoff = parse_exit(p.get("exit_trigger"))
            obs = metar.get(city) or []
            t_ts = temp_trigger_ts(obs, day_lo, day_hi, temp)
            c_ts = None
            if cutoff:
                c_ts = day_lo + cutoff[0] * 3600 + cutoff[1] * 60 + CDT_OFFSET
            cands = [x for x in (t_ts, c_ts) if x is not None and x <= ct]
            if cands:
                exit_ts = min(cands)
                proceeds = box_price(leg1, leg2, exit_ts, "bid")
                if proceeds is None:
                    his_net = hold_net  # couldn't price exit -> treat as hold
                    held += 1
                else:
                    his_net = proceeds - entry
                    if exit_ts == t_ts:
                        exited_temp += 1
                    else:
                        exited_time += 1
            else:
                his_net = hold_net
                held += 1
            his.append(his_net)
            hold.append(hold_net)

    n = len(his)
    print(f"Boxes simulated (priceable entry, both legs): {n}")
    if not n:
        print("No priceable boxes (candle/metar overlap too thin).")
        return
    print(f"  exited on TEMP trigger: {exited_temp} | on TIME cutoff: {exited_time} | held to settle: {held}")
    print()
    print(f"{'Strategy':<22}{'N':>4}{'Avg net ¢/box':>16}{'Total $':>10}")
    print(f"{'HIS exit logic':<22}{n:>4}{st.mean(his):>+15.1f}{sum(his)/100:>+9.2f}")
    print(f"{'hold to settle':<22}{n:>4}{st.mean(hold):>+15.1f}{sum(hold)/100:>+9.2f}")
    print(f"{'his exit − hold':<22}{'':>4}{st.mean(his)-st.mean(hold):>+15.1f}")


if __name__ == "__main__":
    main()
