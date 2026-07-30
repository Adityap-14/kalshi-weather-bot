"""Forward OOS accumulator for the LATE-GATED LOCK-IN signal. READ-ONLY ($0 paper).

Different thesis from peak_logger.py. Instead of "running max held W min -> buy"
(which fires ~mid-day and catches false peaks), this waits until ASOS *proves*
the day's high is locked in, then buys the now-certain bucket — but only logs how
that bucket was actually priced, so we can see if a window exists where the high
is LOCKED yet the bucket is still CHEAP (the only place an edge could live).

Lock-in signal (no hindsight — walk 1-min ASOS chronologically):
  1. Track running max (rm) and reset on every new max.
  2. LATE gate: only consider minutes at/after LATE_UTC_H (past climatological peak
     in US zones; the diurnal high is very unlikely to be beaten this late).
  3. CONFIRMED DECLINE: temp has been continuously >= DECLINE_F below rm for at
     least HOLD_MIN minutes (a sustained fall off the peak, not a brief dip). A
     new running max resets the decline clock — we only fire on the FINAL peak.
  Signal minute = first minute all three hold. Locked bucket = bucket(rm).

Then take the bucket's REAL 1-min Kalshi ask at the signal minute and settle vs
Kalshi public settlement. net = win:(100-ask) - 7% fee · lose:-ask.

NOTE: like peak_logger, this is VALIDATION only — Iowa Mesonet's 1-min archive
lags ~1-2 days, so it cannot be a live trader. It runs NIGHTLY over lag-safe days
to grow a clean OOS sample. A real live trade would need a real-time sub-METAR feed.

Ledger:     C:\\Reports\\PurpleSalmon\\lockin-signals.jsonl
Scoreboard: C:\\Reports\\PurpleSalmon\\lockin-scoreboard.md
"""
from __future__ import annotations
import json, datetime as dt, statistics as st, math
from pathlib import Path

import pavlov_agent_settle as pas       # CITY_SERIES
import pavlov_agent_scraper as pscr     # _live_event_markets (event markets w/ results)
import latency_test as lt               # pull_1min_obs, pull_1min_candles, cents, station_ids

REPORTS = Path(r"C:\Reports\PurpleSalmon")
LEDGER = REPORTS / "lockin-signals.jsonl"
SCORE = REPORTS / "lockin-scoreboard.md"

# --- signal parameters (tune from the scoreboard) ---
LATE_UTC_H = 21          # >= ~4-5pm Eastern/Central, ~2pm Pacific — past the diurnal peak
DECLINE_F = 3.0          # temp must be this many °F below the running max
HOLD_MIN = 30            # ...continuously, for at least this many minutes
CHEAP_ASK_MAX = 92       # scoreboard breaks out the "locked AND still <= this ask" cohort

LOOKBACK_LO, LOOKBACK_HI = 8, 2          # process days [today-8 .. today-2] (ASOS lag-safe)


def logged() -> set:
    done = set()
    if LEDGER.exists():
        for ln in LEDGER.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(ln); done.add((r["date"], r["city"]))
            except (json.JSONDecodeError, KeyError):
                pass
    return done


def ask_at(cs, t):
    ch = None
    for c in sorted(cs, key=lambda x: x.get("end_period_ts", 0)):
        if c.get("end_period_ts", 0) <= t:
            ch = c
        else:
            break
    return (lt.cents(ch, "yes_ask"), lt.cents(ch, "yes_bid")) if ch else (None, None)


def find_lockin(obs: list) -> tuple | None:
    """Return (sig_ts, running_max, drop_at_sig, mins_since_peak) for the first
    minute the late + confirmed-decline lock-in fires, else None. No hindsight:
    only obs up to each candidate minute are used."""
    rm = -999.0
    rmt = None            # time of current running max
    decline_start = None  # first minute temp went/stayed >= DECLINE_F below rm
    for t, tf in obs:
        if tf > rm:
            # New peak — reset decline tracking; the high isn't locked yet.
            rm = tf; rmt = t; decline_start = None
            continue
        below = (rm - tf) >= DECLINE_F
        if below:
            if decline_start is None:
                decline_start = t
        else:
            # Recovered to within DECLINE_F of the max — decline not sustained.
            decline_start = None
        if (decline_start is not None
                and (t - decline_start) >= HOLD_MIN * 60
                and dt.datetime.fromtimestamp(t, dt.timezone.utc).hour >= LATE_UTC_H):
            return t, rm, round(rm - tf, 1), round((t - rmt) / 60.0) if rmt else None
    return None


def process_day(d: dt.date, sids: dict) -> list:
    day_s = d.isoformat()
    done = logged()
    out = []
    for city, series in pas.CITY_SERIES.items():
        if (day_s, city) in done:
            continue
        sid = sids.get(city)
        if not sid:
            continue
        obs = sorted(lt.pull_1min_obs(sid, day_s))
        if len(obs) < 60:
            continue
        found = find_lockin(obs)
        if found is None:
            continue
        sig, rm, drop_at_sig, mins_since_peak = found
        mkts = [m for m in pscr._live_event_markets(series, d)
                if m.get("strike_type") == "between" and m.get("floor_strike") is not None]
        bkt = next((m for m in mkts if m["floor_strike"] - 0.5 <= rm <= m["cap_strike"]), None)
        if not bkt:
            continue
        cs = lt.pull_1min_candles(series, bkt["ticker"], sig - 1800, sig + 600)
        ask, bid = ask_at(cs, sig)
        if ask is None or not (0 < ask < 100):
            continue
        won = (bkt.get("result") == "yes")
        net = ((100 - ask) - round(0.07 * (100 - ask))) if won else -ask
        out.append({
            "date": day_s, "city": city, "series": series,
            "ticker": bkt["ticker"], "floor": bkt["floor_strike"], "cap": bkt["cap_strike"],
            "running_max_f": rm, "sig_hour_utc": dt.datetime.fromtimestamp(sig, dt.timezone.utc).hour,
            "drop_at_sig_f": drop_at_sig, "mins_since_peak": mins_since_peak,
            "ask": ask, "bid": bid, "won": bool(won), "net_cents": net,
            "params": {"late_utc_h": LATE_UTC_H, "decline_f": DECLINE_F, "hold_min": HOLD_MIN},
            "logged_at": dt.datetime.now().isoformat(timespec="seconds"),
        })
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
            print(f"[lockin] {r['date']} {r['city']:<12} bucket {r['floor']}-{r['cap']} "
                  f"ask {r['ask']}c (drop {r['drop_at_sig_f']}F @ {r['sig_hour_utc']}UTC) -> "
                  f"{'WIN' if r['won'] else 'loss'} net {r['net_cents']:+}c")
    print(f"[lockin_logger] +{len(new)} new OOS signals")

    rows = []
    if LEDGER.exists():
        for ln in LEDGER.read_text(encoding="utf-8").splitlines():
            try:
                rows.append(json.loads(ln))
            except json.JSONDecodeError:
                pass
    write_scoreboard(rows)


def _cohort_line(rows: list, label: str) -> str:
    n = len(rows)
    if not n:
        return f"- {label}: **0** signals"
    wins = sum(r["won"] for r in rows)
    ev = st.mean(r["net_cents"] for r in rows)
    ak = st.mean(r["ask"] for r in rows)
    se = math.sqrt((wins / n) * (1 - wins / n) / n) * 100 if 0 < wins < n else 0
    edge = 100 * wins / n - ak
    return (f"- {label}: **{n}**  ·  win {100*wins/n:.0f}% vs ask {ak:.0f}c  ·  "
            f"net EV **{ev:+.1f}c**  ·  edge {edge:+.0f}pts ({edge/se if se else 0:.1f} sigma)")


def write_scoreboard(rows: list):
    lines = ["# Late-Gated Lock-In Forward Scoreboard (OOS)", "",
             f"Generated {dt.datetime.now().isoformat(timespec='seconds')}", "",
             f"**$0 forward OOS test of the late-gated lock-in signal** "
             f"(fires only after {LATE_UTC_H}:00 UTC once the temp has held "
             f">={DECLINE_F:.0f}F below the running max for {HOLD_MIN}min — i.e. the "
             f"day's high is confirmed locked — then buys bucket(running-max) at its "
             f"real 1-min Kalshi ask, no hindsight). The KEY question is the cheap "
             f"cohort: is there a window where the high is locked yet the bucket still "
             f"asks <= {CHEAP_ASK_MAX}c? NOTE: validation only; a live trade needs a "
             f"real-time sub-METAR feed (this archive lags ~1-2d).", ""]
    lines.append(_cohort_line(rows, "ALL lock-in signals"))
    lines.append(_cohort_line([r for r in rows if r["ask"] <= CHEAP_ASK_MAX],
                              f"CHEAP cohort (ask <= {CHEAP_ASK_MAX}c) — the edge test"))
    lines.append(_cohort_line([r for r in rows if r["ask"] > CHEAP_ASK_MAX],
                              f"already-priced cohort (ask > {CHEAP_ASK_MAX}c)"))
    lines += ["", "| Date | City | Bucket | Ask | Drop°F | hUTC | Result | Net¢ |",
              "|------|------|--------|-----|--------|------|--------|------|"]
    for r in sorted(rows, key=lambda x: (x["date"], x["city"])):
        lines.append(f"| {r['date']} | {r['city']} | {r['floor']}-{r['cap']} | {r['ask']} | "
                     f"{r.get('drop_at_sig_f','')} | {r.get('sig_hour_utc','')} | "
                     f"{'WIN' if r['won'] else 'loss'} | {r['net_cents']:+} |")
    SCORE.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"[scoreboard] {SCORE}")


if __name__ == "__main__":
    main()
