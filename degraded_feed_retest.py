"""Degraded-feed retest of the peak signal. READ-ONLY ($0 paper).

The forward scoreboard validates the peak lead on the IEM 1-min archive — which
lags 1-2 days and can't be traded. The only free real-time feed (api.weather.gov
5-min ASOS, probed 6/10) is degraded three ways: 5-min cadence, whole-degC
rounding, ~20-min delivery lag. THIS is the go/no-go test: re-run the exact base
detector on the degraded stream and price entries at the real 1-min Kalshi ask at
the moment the lagged signal actually fires. If EV survives, a live trader is
buildable on the free feed; if not, the peak thread dies absent a paid feed.

Head-to-head vs the base ledger on the same city-days (obs from obs_cache).
Report: C:\\Reports\\PurpleSalmon\\degraded-feed-retest.md
"""
from __future__ import annotations
import json, math, time, glob, datetime as dt, statistics as st
from pathlib import Path

import pavlov_agent_settle as pas
import pavlov_agent_scraper as pscr
import latency_test as lt
from peak_logger import find_signal, ask_at, W_MIN, AFTERNOON_UTC_H

REPORTS = Path(r"C:\Reports\PurpleSalmon")
OBS_CACHE = REPORTS / "obs_cache"
LEDGER = REPORTS / "peak-signals.jsonl"
OUT = REPORTS / "degraded-feed-retest.md"
OUT_JSONL = REPORTS / "degraded-feed-retest.jsonl"

LAG_S = 20 * 60          # median delivery lag measured by feed_probe (6/10)
CADENCE_MIN = 5          # feed serves one ob per 5 min
FEE_RATE = 0.07          # same approximation as peak_logger


def degrade(obs):
    """1-min (ts, tempF) -> what the free feed shows: 5-min cadence, whole-degC."""
    out = []
    for t, tf in obs:
        if (t // 60) % CADENCE_MIN:
            continue
        c = round((tf - 32.0) * 5.0 / 9.0)
        out.append((t, round(c * 9.0 / 5.0 + 32.0, 1)))
    return out


def base_rows():
    rows = {}
    for ln in LEDGER.read_text(encoding="utf-8").splitlines():
        try:
            r = json.loads(ln)
        except json.JSONDecodeError:
            continue
        if r.get("variant", "base") == "base":
            rows[(r["date"], r["city"])] = r
    return rows


def _stat(rows):
    n = len(rows)
    if not n:
        return None
    wins = sum(r["won"] for r in rows)
    ev = st.mean(r["net_cents"] for r in rows)
    ak = st.mean(r["ask"] for r in rows)
    se = math.sqrt((wins / n) * (1 - wins / n) / n) * 100 if 0 < wins < n else 0
    edge = 100 * wins / n - ak
    return n, 100 * wins / n, ak, ev, edge, (edge / se if se else 0), sum(r["net_cents"] for r in rows) / 100


def main():
    sid_city = {v: k for k, v in lt.station_ids().items()}
    base = base_rows()

    results, dropped = [], []
    mkt_cache: dict[tuple, list] = {}
    for f in sorted(glob.glob(str(OBS_CACHE / "*.json"))):
        name = Path(f).stem                      # e.g. ATL_2026-05-24
        sid, _, day_s = name.partition("_")
        city = sid_city.get(sid)
        if not city or (day_s, city) not in base:
            continue                             # apples-to-apples: only base-signal days
        series = pas.CITY_SERIES[city]
        b = base[(day_s, city)]
        try:
            obs = sorted(tuple(x) for x in json.load(open(f, encoding="utf-8")))
        except (json.JSONDecodeError, OSError):
            continue
        deg = degrade(obs)
        if len(deg) < 12:
            continue
        sig, rm, _rmt = find_signal(deg, W_MIN, AFTERNOON_UTC_H, 0.0)
        if sig is None:
            dropped.append({"date": day_s, "city": city, "why": "no signal on degraded stream"})
            continue
        fire = sig + LAG_S                       # decision happens when the ob arrives
        d = dt.date.fromisoformat(day_s)
        key = (series, day_s)
        if key not in mkt_cache:
            mkt_cache[key] = [m for m in pscr._live_event_markets(series, d)
                              if m.get("strike_type") == "between" and m.get("floor_strike") is not None]
            time.sleep(0.15)
        # settlement is whole-degF; the degC-int feed yields fractional degF (82.4)
        # that falls in bucket gaps — a live trader buckets the nearest whole degF
        rm_f = round(rm)
        bkt = next((m for m in mkt_cache[key]
                    if m["floor_strike"] - 0.5 <= rm_f <= m["cap_strike"]), None)
        if not bkt:
            dropped.append({"date": day_s, "city": city, "why": f"no bucket for degraded max {rm}"})
            continue
        cs = lt.pull_1min_candles(series, bkt["ticker"], fire - 1800, fire + 600)
        time.sleep(0.15)
        ask, _bid = ask_at(cs, fire)
        if ask is None or not (0 < ask < 100):
            dropped.append({"date": day_s, "city": city, "why": "no quote at lagged fire time"})
            continue
        won = (bkt.get("result") == "yes")
        net = ((100 - ask) - round(FEE_RATE * (100 - ask))) if won else -ask
        results.append({"date": day_s, "city": city, "ticker": bkt["ticker"],
                        "floor": bkt["floor_strike"], "cap": bkt["cap_strike"],
                        "deg_max_f": rm, "ask": ask, "won": bool(won), "net_cents": net,
                        "fire_hour_utc": dt.datetime.utcfromtimestamp(fire).hour,
                        "same_bucket_as_base": bkt["ticker"] == b["ticker"],
                        "base_ask": b["ask"], "base_won": b["won"], "base_net": b["net_cents"],
                        "sig_shift_min": None})
        print(f"[deg] {day_s} {city:<13} {bkt['floor_strike']}-{bkt['cap_strike']} ask {ask}c "
              f"-> {'WIN' if won else 'loss'} {net:+}c  (base {b['ask']}c {'W' if b['won'] else 'L'})")

    with OUT_JSONL.open("w", encoding="utf-8") as fh:
        for r in results:
            fh.write(json.dumps(r) + "\n")

    # --- report ---
    matched_base = [{"ask": r["base_ask"], "won": r["base_won"], "net_cents": r["base_net"]}
                    for r in results]
    sd = _stat(results)
    sb = _stat(matched_base)
    same = sum(r["same_bucket_as_base"] for r in results)
    lines = ["# Degraded-Feed Retest (free 5-min ASOS feed, +20-min lag, whole-degC)", "",
             f"Generated {dt.datetime.now().isoformat(timespec='seconds')}  ·  "
             f"matched city-days {len(results)}  ·  dropped {len(dropped)}", "",
             "**Go/no-go for a live peak trader on the free api.weather.gov feed.** Same base "
             "detector, same days, but the obs stream is degraded to what the feed actually "
             "serves and the entry is priced at the real Kalshi ask 20 min after the signal ob. "
             "Base = the 1-min-archive scoreboard on the SAME matched days.", ""]
    if sd and sb:
        for label, s in (("DEGRADED (tradable)", sd), ("BASE (same days, untradable archive)", sb)):
            n, w, ak, ev, ed, sg, tot = s
            lines.append(f"- {label}: **{n}**  ·  win {w:.0f}% vs ask {ak:.0f}c  ·  net EV "
                         f"**{ev:+.1f}c**  ·  edge {ed:+.0f}pts ({sg:.1f} sigma)  ·  tot ${tot:+.2f}")
        lines += ["", f"- picked the SAME bucket as base on **{same}/{len(results)}** "
                      f"({100*same/len(results):.0f}%) — divergence = whole-degC rounding moving the running max.",
                  f"- haircut vs base on matched days: **{sd[3]-sb[3]:+.1f}c/signal**."]
    if dropped:
        why = {}
        for r in dropped:
            why[r["why"].split(" on ")[0]] = why.get(r["why"].split(" on ")[0], 0) + 1
        lines += ["", "## Dropped (base had a signal, degraded run did not trade)", ""]
        for r in dropped:
            lines.append(f"- {r['date']} {r['city']}: {r['why']}")
    lines += ["", "## Signals", "",
              "| Date | City | Bucket | Ask | Result | Net¢ | Same bkt | Base net¢ |",
              "|------|------|--------|-----|--------|------|----------|-----------|"]
    for r in sorted(results, key=lambda x: (x["date"], x["city"])):
        lines.append(f"| {r['date']} | {r['city']} | {r['floor']}-{r['cap']} | {r['ask']} | "
                     f"{'WIN' if r['won'] else 'loss'} | {r['net_cents']:+} | "
                     f"{'y' if r['same_bucket_as_base'] else 'N'} | {r['base_net']:+} |")
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\n[report] {OUT}")
    if sd and sb:
        print(f"[verdict] degraded EV {sd[3]:+.1f}c vs base {sb[3]:+.1f}c on {sd[0]} matched signals")


if __name__ == "__main__":
    main()
