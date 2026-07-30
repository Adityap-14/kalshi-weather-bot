"""Forward OOS accumulator for the 1-min-obs peak-detection lead. READ-ONLY ($0 paper).

NOTE: a truly LIVE trade needs a real-time sub-METAR feed (Iowa Mesonet's 1-min
archive lags ~1-2 days). So this can't be a live trader — but it IS the honest way
to validate the hypothesis: run NIGHTLY, reconstruct each newly-settled day's
no-hindsight signal at the REAL 1-min Kalshi ask, settle it, and grow the OOS sample.

Per day/city: walk 1-min ASOS, when running max holds W min (afternoon) buy the
running-max bucket at its real 1-min ask at the signal minute; settle vs Kalshi.
Backtest hint: 6-city +8.7c / all-20 +3.7c @1.0sigma (unproven) — this confirms forward.

Ledger:     C:\\Reports\\PurpleSalmon\\peak-signals.jsonl
Scoreboard: C:\\Reports\\PurpleSalmon\\peak-scoreboard.md
"""
from __future__ import annotations
import json, datetime as dt, statistics as st, math
from pathlib import Path

import pavlov_agent_settle as pas       # CITY_SERIES, winning_bucket
import pavlov_agent_scraper as pscr     # _live_event_markets (event markets w/ results)
import latency_test as lt               # pull_1min_obs, pull_1min_candles, cents, ts, station_ids

REPORTS = Path(r"C:\Reports\PurpleSalmon")
LEDGER = REPORTS / "peak-signals.jsonl"
SCORE = REPORTS / "peak-scoreboard.md"
W_MIN = 45
AFTERNOON_UTC_H = 19
LOOKBACK_LO, LOOKBACK_HI = 8, 2          # process days [today-8 .. today-2] (ASOS lag-safe)

# Detector-timing variants, forward-tracked HEAD-TO-HEAD vs base. Root cause of losses:
# the base detector (hold 45m, UTC>=19 = 11am PDT) fires on false midday peaks -> temp
# breaks past the cap. Each variant tightens the trigger; (name, hold_min, min_utc_h, decline_f).
VARIANTS = [
    ("base",     W_MIN, AFTERNOON_UTC_H, 0.0),   # current behavior
    ("hold90",   90,    AFTERNOON_UTC_H, 0.0),   # require the peak to hold 90m (more confirmed)
    ("late21",   W_MIN, 21,              0.0),   # don't fire before 21 UTC (true afternoon)
    ("decline1", W_MIN, AFTERNOON_UTC_H, 1.0),   # require temp to roll >=1F off the running max
]


def logged():
    done = set()
    if LEDGER.exists():
        for ln in LEDGER.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(ln); done.add((r["date"], r["city"], r.get("variant", "base")))
            except (json.JSONDecodeError, KeyError):
                pass
    return done


def find_signal(obs, hold_min, min_hour, decline_f):
    """First minute where the running-max peak has held hold_min, it's past min_hour UTC,
    and (optionally) temp has rolled decline_f below the peak. Returns (sig_ts, rm, rmt)."""
    rm = -999.0; rmt = None
    for t, tf in obs:
        if tf > rm:
            rm = tf; rmt = t
        if (rmt and (t - rmt) >= hold_min * 60
                and dt.datetime.utcfromtimestamp(t).hour >= min_hour
                and (decline_f <= 0 or (rm - tf) >= decline_f)):
            return t, rm, rmt
    return None, None, None


def ask_at(cs, t):
    ch = None
    for c in sorted(cs, key=lambda x: x.get("end_period_ts", 0)):
        if c.get("end_period_ts", 0) <= t:
            ch = c
        else:
            break
    return (lt.cents(ch, "yes_ask"), lt.cents(ch, "yes_bid")) if ch else (None, None)


def process_day(d: dt.date, sids: dict):
    day_s = d.isoformat()
    done = logged()
    out = []
    for city, series in pas.CITY_SERIES.items():
        if all((day_s, city, v[0]) in done for v in VARIANTS):
            continue
        sid = sids.get(city)
        if not sid:
            continue
        obs = sorted(lt.pull_1min_obs(sid, day_s))
        if len(obs) < 60:
            continue
        day_max_f = round(max(tf for _, tf in obs), 1)
        mkts = None
        for vname, hold_min, min_hour, decline_f in VARIANTS:
            if (day_s, city, vname) in done:
                continue
            sig, rm, rmt = find_signal(obs, hold_min, min_hour, decline_f)
            if sig is None:
                continue
            if mkts is None:   # fetch event markets once per city-day, reuse across variants
                mkts = [m for m in pscr._live_event_markets(series, d)
                        if m.get("strike_type") == "between" and m.get("floor_strike") is not None]
            bkt = next((m for m in mkts if m["floor_strike"] - 0.5 <= rm <= m["cap_strike"]), None)
            if not bkt:
                continue
            cs = lt.pull_1min_candles(series, bkt["ticker"], sig - 1800, sig + 600)
            ask, bid = ask_at(cs, sig)
            if ask is None or not (0 < ask < 100):
                continue
            # diagnostics: how far temp rose AFTER we called the peak (>0 = false peak)
            post = [tf for tt, tf in obs if tt > sig]
            post_rise_f = round(max(post) - rm, 1) if post else 0.0
            won = (bkt.get("result") == "yes")
            net = ((100 - ask) - round(0.07 * (100 - ask))) if won else -ask
            out.append({"date": day_s, "city": city, "series": series, "variant": vname,
                        "ticker": bkt["ticker"], "floor": bkt["floor_strike"],
                        "cap": bkt["cap_strike"], "running_max_f": rm,
                        "ask": ask, "bid": bid, "won": bool(won), "net_cents": net,
                        "sig_hour_utc": dt.datetime.utcfromtimestamp(sig).hour,
                        "held_min": round((sig - rmt) / 60),
                        "post_rise_f": post_rise_f, "day_max_f": day_max_f,
                        "logged_at": dt.datetime.now().isoformat(timespec="seconds")})
    return out


def main():
    sids = lt.station_ids()
    today = dt.date.today()
    new = []
    for back in range(LOOKBACK_HI, LOOKBACK_LO + 1):
        new += process_day(today - dt.timedelta(days=back), sids)
    if new:
        with LEDGER.open("a", encoding="utf-8") as fh:
            for r in new:
                fh.write(json.dumps(r) + "\n")
        for r in new:
            print(f"[signal] {r['date']} {r['city']:<12} bucket {r['floor']}-{r['cap']} "
                  f"ask {r['ask']}c -> {'WIN' if r['won'] else 'loss'} net {r['net_cents']:+}c")
    print(f"[peak_logger] +{len(new)} new OOS signals")

    rows = []
    if LEDGER.exists():
        for ln in LEDGER.read_text(encoding="utf-8").splitlines():
            try: rows.append(json.loads(ln))
            except json.JSONDecodeError: pass
    write_scoreboard(rows)


# Candidate ask-band gates, tracked FORWARD. Diagnosis: every loss is an upside
# breakout; the 55-80c band is efficient (ask~win%) = ~breakeven churn that adds the
# drawdown; edge concentrates in cheap-uncertain buckets. These are NOT validated edge
# until their OOS N grows -- the table forward-tests them, it does not claim them.
POLICIES = [
    ("ask 30-55 (edge band)",        lambda r: 30 <= r["ask"] < 55),
    ("ask<=55 (edge+cheap tails)",   lambda r: r["ask"] <= 55),
    ("drop dead zone 55-80",         lambda r: not (55 <= r["ask"] < 80)),
    ("edge+locked (30-55 or 80-93)", lambda r: (30 <= r["ask"] < 55) or (80 <= r["ask"] < 93)),
]


def _stat(rows):
    n = len(rows)
    if not n:
        return None
    wins = sum(r["won"] for r in rows)
    ev = st.mean(r["net_cents"] for r in rows)
    ak = st.mean(r["ask"] for r in rows)
    se = math.sqrt((wins/n)*(1-wins/n)/n)*100 if 0 < wins < n else 0
    edge = 100*wins/n - ak
    return n, 100*wins/n, ak, ev, edge, (edge/se if se else 0), sum(r["net_cents"] for r in rows)/100


def write_scoreboard(rows):
    lines = ["# Peak-Detection Forward Scoreboard (OOS)", "",
             f"Generated {dt.datetime.now().isoformat(timespec='seconds')}", "",
             "**$0 forward OOS test of the 1-min-obs peak lead** (W=45min hold, real 1-min "
             "Kalshi ask, no hindsight). Backtest: 6-city +8.7c / all-20 +3.7c @1.0sigma — "
             "this grows clean forward N to confirm or kill it. NOTE: validation only; a live "
             "trade needs a real-time sub-METAR feed (this archive lags ~1-2d).", ""]
    base_rows = [r for r in rows if r.get("variant", "base") == "base"]
    base = _stat(base_rows)
    if base:
        bn, bw, bak, bev, bed, bsg, btot = base
        lines.append(f"- OOS signals (base detector): **{bn}**  ·  win {bw:.0f}% vs ask {bak:.0f}c  ·  "
                     f"net EV **{bev:+.1f}c**  ·  edge {bed:+.0f}pts ({bsg:.1f} sigma)  ·  tot ${btot:+.2f}")
    # detector-timing variants, head-to-head on the dates where variants exist (fair vs base)
    vdates = {r["date"] for r in rows if r.get("variant", "base") != "base"}
    if vdates:
        lines += ["", f"## Detector variants (head-to-head on {len(vdates)} common dates, forward)", "",
                  "| Variant | n | Win% | Ask | EV¢ | sigma | Tot$ |",
                  "|---------|---|------|-----|-----|-------|------|"]
        for vname, *_ in VARIANTS:
            s = _stat([r for r in rows if r.get("variant", "base") == vname and r["date"] in vdates])
            if s:
                pn, pw, pak, pev, _ped, psg, ptot = s
                lines.append(f"| {vname} | {pn} | {pw:.0f}% | {pak:.0f} | {pev:+.1f} | {psg:.1f} | {ptot:+.2f} |")
    lines += ["", "## Candidate ask-band gates (base detector; forward-tracked, in-sample until N grows)", "",
              "| Policy | n | Win% | Ask | EV¢ | sigma | Tot$ |",
              "|--------|---|------|-----|-----|-------|------|"]
    for label, pred in POLICIES:
        s = _stat([r for r in base_rows if pred(r)])
        if s:
            pn, pw, pak, pev, _ped, psg, ptot = s
            lines.append(f"| {label} | {pn} | {pw:.0f}% | {pak:.0f} | {pev:+.1f} | {psg:.1f} | {ptot:+.2f} |")
    diag = [r for r in rows if "post_rise_f" in r]
    if diag:
        fp = sum(1 for r in diag if r["post_rise_f"] > 0)
        losses = [r for r in diag if not r["won"]]
        mlr = st.mean(r["post_rise_f"] for r in losses) if losses else 0.0
        mhr = st.mean(r["sig_hour_utc"] for r in diag)
        lines += ["", "## False-peak diagnostics (records logged after schema upgrade)",
                  f"- breakout above running-max after signal in **{fp}/{len(diag)}** "
                  f"({100*fp/len(diag):.0f}%); mean breakout on LOSSES **{mlr:+.1f}°F**; "
                  f"mean signal hour {mhr:.1f} UTC (earlier = more false midday peaks)."]
    lines += ["", "## Base-detector signals", "",
              "| Date | City | Bucket | Ask | Result | Net¢ |",
              "|------|------|--------|-----|--------|------|"]
    for r in sorted(base_rows, key=lambda x: (x["date"], x["city"])):
        lines.append(f"| {r['date']} | {r['city']} | {r['floor']}-{r['cap']} | {r['ask']} | "
                     f"{'WIN' if r['won'] else 'loss'} | {r['net_cents']:+} |")
    SCORE.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"[scoreboard] {SCORE}")


if __name__ == "__main__":
    main()
