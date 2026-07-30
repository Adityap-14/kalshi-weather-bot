"""IN-SAMPLE backtest of the peak-detector timing variants over the existing ledger
date range. Reconstructs every variant from raw 1-min obs (same machinery as
peak_logger) and reports a fair head-to-head. READ-ONLY: does NOT touch the live
ledger. Results are in-sample (days already happened) -- the variants are principled
timing rules, not fit to the data, so this answers "does firing later help on the
days we have" while the nightly job accrues the true forward sample.

Output: C:\\Reports\\PurpleSalmon\\peak-variants-backtest.md
"""
from __future__ import annotations
import json, datetime as dt, time
from pathlib import Path

import peak_logger as pl
import latency_test as lt
import pavlov_agent_settle as pas
import pavlov_agent_scraper as pscr

OUT = pl.REPORTS / "peak-variants-backtest.md"


def ledger_dates():
    days = set()
    for ln in pl.LEDGER.read_text(encoding="utf-8").splitlines():
        try:
            days.add(json.loads(ln)["date"])
        except (json.JSONDecodeError, KeyError):
            pass
    return sorted(days)


def all_dates(start="2026-03-28", end="2026-06-06"):
    """Full backtest window: Kalshi cache + obs go back to late March. Union with the
    forward ledger dates. This is the OUT-OF-SAMPLE stress test — most of this range
    predates the 6/6 diagnosis the fix was designed on."""
    s = dt.date.fromisoformat(start); e = dt.date.fromisoformat(end)
    rng = {(s + dt.timedelta(days=i)).isoformat() for i in range((e - s).days + 1)}
    return sorted(rng | set(ledger_dates()))


def obs_with_retry(sid, day_s, tries=4):
    """Iowa Mesonet throttles under bursts and returns empty. Retry w/ backoff so a
    throttle isn't misread as 'no data'. (Genuinely-empty days waste a few calls — fine.)"""
    o = []
    for i in range(tries):
        o = sorted(lt.pull_1min_obs(sid, day_s))
        if len(o) >= 60:
            return o
        time.sleep(2.5 * (i + 1))
    return o


def run():
    sids = lt.station_ids()
    days = all_dates()
    print(f"[backtest] {len(days)} days {days[0]}..{days[-1]}", flush=True)
    rows = []
    for day_s in days:
        d = dt.date.fromisoformat(day_s)
        for city, series in pas.CITY_SERIES.items():
            sid = sids.get(city)
            if not sid:
                continue
            obs = obs_with_retry(sid, day_s)
            time.sleep(0.3)                       # pace Iowa Mesonet to avoid throttling
            if len(obs) < 60:
                continue
            mkts = None
            for vname, hold_min, min_hour, decline_f in pl.VARIANTS:
                sig, rm, rmt = pl.find_signal(obs, hold_min, min_hour, decline_f)
                if sig is None:
                    continue
                if mkts is None:
                    mkts = [m for m in pscr._live_event_markets(series, d)
                            if m.get("strike_type") == "between" and m.get("floor_strike") is not None]
                bkt = next((m for m in mkts if m["floor_strike"] - 0.5 <= rm <= m["cap_strike"]), None)
                if not bkt:
                    continue
                cs = lt.pull_1min_candles(series, bkt["ticker"], sig - 1800, sig + 600)
                ask, bid = pl.ask_at(cs, sig)
                if ask is None or not (0 < ask < 100):
                    continue
                won = (bkt.get("result") == "yes")
                net = ((100 - ask) - round(0.07 * (100 - ask))) if won else -ask
                rows.append({"date": day_s, "city": city, "variant": vname,
                             "ask": ask, "won": bool(won), "net_cents": net,
                             "sig_hour_utc": dt.datetime.utcfromtimestamp(sig).hour})
        print(f"[{day_s}] cumulative rows: {len(rows)}", flush=True)
    write(rows, days)


SPLIT = "2026-05-24"   # EARLY (< this) = data unseen when the fix was designed; LATE = diagnosis window


def variant_table(rows, dates):
    out = ["| Variant | n | Win% | Ask | EV¢ | sigma | Tot$ | mean sig hr UTC |",
           "|---------|---|------|-----|-----|-------|------|-----------------|"]
    for vname, *_ in pl.VARIANTS:
        rs = [r for r in rows if r["variant"] == vname and r["date"] in dates]
        s = pl._stat(rs)
        if s:
            n, w, ak, ev, _ed, sg, tot = s
            mh = sum(r["sig_hour_utc"] for r in rs) / len(rs)
            out.append(f"| {vname} | {n} | {w:.0f}% | {ak:.0f} | {ev:+.1f} | {sg:.1f} | {tot:+.2f} | {mh:.1f} |")
    return out


def write(rows, days):
    common = {r["date"] for r in rows if r["variant"] != "base"}
    if not common:
        OUT.write_text("# Peak-Detector Variant Backtest\n\nno data (all obs pulls empty — "
                       "likely Iowa Mesonet throttling)\n", encoding="utf-8")
        print("[backtest] NO DATA — obs feed returned nothing", flush=True)
        return
    early = {d for d in common if d < SPLIT}
    late = {d for d in common if d >= SPLIT}
    lines = ["# Peak-Detector Variant Backtest (extended history)", "",
             f"Generated {dt.datetime.now().isoformat(timespec='seconds')}  ·  "
             f"{len(common)} dates {min(common)}..{max(common)}", "",
             "Timing variants over the FULL available window. The EARLY split predates the "
             "6/6 diagnosis the fix was designed on, so it is a genuine out-of-sample check: "
             "if late21/hold90 hold up in EARLY too, the fix is not just curve-fit to the "
             "days I looked at.", "",
             "## ALL dates"]
    lines += variant_table(rows, common)
    lines += ["", f"## EARLY (< {SPLIT}) — out-of-sample (n dates {len(early)})"]
    lines += variant_table(rows, early)
    lines += ["", f"## LATE (>= {SPLIT}) — original diagnosis window (n dates {len(late)})"]
    lines += variant_table(rows, late)
    # ask-band gate x variant: does the timing fix lift the edge band too?
    lines += ["", "## EV¢ by ask-band gate × variant", "",
              "| Gate | " + " | ".join(v[0] for v in pl.VARIANTS) + " |",
              "|------|" + "|".join("---" for _ in pl.VARIANTS) + "|"]
    for label, pred in pl.POLICIES:
        cells = []
        for vname, *_ in pl.VARIANTS:
            s = pl._stat([r for r in rows if r["variant"] == vname and r["date"] in common and pred(r)])
            cells.append(f"{s[3]:+.1f}(n{s[0]})" if s else "—")
        lines.append(f"| {label} | " + " | ".join(cells) + " |")
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"[backtest] wrote {OUT}", flush=True)


if __name__ == "__main__":
    run()
