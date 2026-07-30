"""TRUE real-time paper test of the peak signal on the FREE feed. READ-ONLY ($0).

The degraded-feed retest (6/12) showed the peak edge survives the free
api.weather.gov 5-min ASOS feed nearly intact (+4.5c vs +4.9c base on 146 matched
city-days). This is the last link: run the SAME base detector against the live
feed during the trading window and log the LIVE Kalshi ask at the actual moment
each signal fires — real lag, real outages, real quotes, no simulation.

Run every 5 min, 18:00-23:59 UTC (11am-5pm PDT) via scheduled task. Settles
pending records from prior days on each run. NEVER places orders.

Ledger:     C:\\Reports\\PurpleSalmon\\realtime-peak-paper.jsonl
Scoreboard: C:\\Reports\\PurpleSalmon\\realtime-peak-scoreboard.md
"""
from __future__ import annotations
import json, math, datetime as dt, statistics as st
from pathlib import Path

import requests

import pavlov_agent_settle as pas                  # CITY_SERIES
import pavlov_agent_scraper as pscr                # _live_event_markets, _market_quote
import latency_test as lt                          # station_ids
from peak_logger import find_signal, W_MIN, AFTERNOON_UTC_H, PEAK_HOUR

from paths import REPORTS
LEDGER = REPORTS / "realtime-peak-paper.jsonl"
SCORE = REPORTS / "realtime-peak-scoreboard.md"
NWS = "https://api.weather.gov/stations/K{sid}/observations"
FEE_RATE = 0.07
WINDOW_UTC = range(18, 24)                         # only fire 18-23 UTC
CONFIRM_MIN = 20                                   # "confirmed peak": enter only once the
# peak has HELD this many minutes (decision_lag>=20m beat <=10m by ~8c/signal in the 6/26
# intraday timing study). Logged as a parallel `confirmed` variant alongside `base` so the
# two forward-track head-to-head; confirmed re-quotes the live ask at the later entry.

S = requests.Session()
S.headers.update({"Accept": "application/geo+json",
                  "User-Agent": "purple-salmon-paper (read-only research)"})


def feed_obs(sid: str, day: str):
    """Live-feed obs for today's 12Z+ window -> sorted [(unix_ts, tempF)]."""
    try:
        r = S.get(NWS.format(sid=sid),
                  params={"start": f"{day}T12:00:00Z", "limit": 500}, timeout=30)
        if r.status_code != 200:
            return []
        out = []
        for f in r.json().get("features", []):
            p = f.get("properties", {})
            tv = (p.get("temperature") or {}).get("value")
            ts = p.get("timestamp")
            if tv is None or not ts:
                continue
            t = int(dt.datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp())
            out.append((t, round(tv * 9.0 / 5.0 + 32.0, 1)))
        return sorted(out)
    except (requests.RequestException, ValueError):
        return []


def load_ledger():
    rows = []
    if LEDGER.exists():
        for ln in LEDGER.read_text(encoding="utf-8").splitlines():
            try:
                rows.append(json.loads(ln))
            except json.JSONDecodeError:
                pass
    return rows


def save_ledger(rows):
    with LEDGER.open("w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r) + "\n")


def settle_pending(rows):
    today = dt.date.today().isoformat()
    n = 0
    for r in rows:
        if r.get("won") is not None or r["date"] >= today:
            continue
        mkts = pscr._live_event_markets(r["series"], dt.date.fromisoformat(r["date"]))
        m = next((m for m in mkts if m.get("ticker") == r["ticker"]), None)
        if not m or m.get("result") not in ("yes", "no"):
            continue
        won = m["result"] == "yes"
        r["won"] = won
        r["net_cents"] = ((100 - r["ask"]) - round(FEE_RATE * (100 - r["ask"]))) if won else -r["ask"]
        n += 1
    return n


def _mk_row(day, city, series, bkt, rm, ask, bid, vol, now, sig, feed_lag_min, variant):
    return {"date": day, "city": city, "series": series, "ticker": bkt["ticker"],
            "floor": bkt["floor_strike"], "cap": bkt["cap_strike"], "running_max_f": rm,
            "ask": ask, "bid": bid, "vol": vol, "won": None, "net_cents": None,
            "sig_obs_ts": sig, "fired_at": now.isoformat(timespec="seconds"),
            "decision_lag_min": round((now.timestamp() - sig) / 60),
            "feed_lag_min": feed_lag_min, "variant": variant}


def scan(rows):
    now = dt.datetime.now(dt.timezone.utc)
    if now.hour not in WINDOW_UTC:
        return 0
    day = now.date().isoformat()
    # Track each variant's fired set independently. base = enter at first detection;
    # confirmed = enter only after the peak has held CONFIRM_MIN+, at the THEN-current ask.
    fired_base = {(r["date"], r["city"]) for r in rows if r.get("variant", "base") == "base"}
    fired_conf = {(r["date"], r["city"]) for r in rows if r.get("variant") == "confirmed"}
    sids = lt.station_ids()
    new = 0
    for city, series in pas.CITY_SERIES.items():
        if (day, city) in fired_base and (day, city) in fired_conf:
            continue
        sid = sids.get(city)
        if not sid:
            continue
        obs = feed_obs(sid, day)
        if len(obs) < 12:
            continue
        sig, rm, _ = find_signal(obs, W_MIN, AFTERNOON_UTC_H, 0.0)
        if sig is None:
            continue
        rm_f = round(rm)                            # degC-int feed -> nearest whole degF
        mkts = [m for m in pscr._live_event_markets(series, now.date())
                if m.get("strike_type") == "between" and m.get("floor_strike") is not None]
        bkt = next((m for m in mkts
                    if m["floor_strike"] - 0.5 <= rm_f <= m["cap_strike"]), None)
        if not bkt:
            continue
        ask, bid, vol = pscr._market_quote(bkt["ticker"])
        if ask is None or not (0 < ask < 100):
            continue
        feed_lag_min = round((now.timestamp() - obs[-1][0]) / 60)
        lag = round((now.timestamp() - sig) / 60)
        variants = []
        if (day, city) not in fired_base:
            variants.append("base")                 # immediate: first detection (unchanged)
        if (day, city) not in fired_conf and lag >= CONFIRM_MIN:
            variants.append("confirmed")            # only once the peak has held CONFIRM_MIN+
        for variant in variants:
            rows.append(_mk_row(day, city, series, bkt, rm, ask, bid, vol,
                                now, sig, feed_lag_min, variant))
            print(f"[fire:{variant}] {city} {bkt['floor_strike']}-{bkt['cap_strike']} "
                  f"ask {ask}c (decision lag {lag}m)")
            new += 1
    return new


def _stat(rows):
    n = len(rows)
    if not n:
        return None
    wins = sum(r["won"] for r in rows)
    nets = [r["net_cents"] for r in rows]
    ev = st.mean(nets)
    ak = st.mean(r["ask"] for r in rows)
    edge = 100 * wins / n - ak
    # Significance of the GATED quantity (net EV per signal): the t-stat of
    # net_cents. The old z = edge/se(winrate) tested the gross edge (fee-free,
    # always larger than net EV) and ignored ask variance, so it overstated
    # significance and could fund a strategy whose net EV was not 2-sigma > 0.
    se = st.stdev(nets) / math.sqrt(n) if n > 1 else 0.0
    sigma = ev / se if se else 0.0
    return n, 100 * wins / n, ak, ev, edge, sigma, sum(nets) / 100


def write_scoreboard(rows):
    settled = [r for r in rows if r.get("won") is not None]
    pending = [r for r in rows if r.get("won") is None]
    lines = ["# REAL-TIME Peak Paper Scoreboard (live free feed, live asks)", "",
             f"Generated {dt.datetime.now().isoformat(timespec='seconds')}  ·  "
             f"settled {len(settled)}  ·  pending {len(pending)}", "",
             "**The funding gate.** Signals fired by the live api.weather.gov feed at live "
             "Kalshi asks — no simulation anywhere. Sim baselines: archive +5.1c (N=205), "
             "degraded-feed sim +4.5c (N=146). GATE: fund $50 / 1-contract sizing only if "
             "this stays >= +3c with >= 2 sigma at N >= 100.", ""]
    s = _stat(settled)
    if s:
        n, w, ak, ev, ed, sg, tot = s
        lines.append(f"- LIVE-FEED signals: **{n}**  ·  win {w:.0f}% vs ask {ak:.0f}c  ·  net EV "
                     f"**{ev:+.1f}c**  ·  edge {ed:+.0f}pts ({sg:.1f} sigma)  ·  tot ${tot:+.2f}")
    # Variant head-to-head (added 6/26): base = enter at first detection; confirmed = wait
    # until the peak has held >=20 min, then enter at the then-current ask. Tests whether
    # the +4.7c-vs--3.6c decision-lag gradient from the 6/26 timing study is a real edge.
    if settled:
        lines += ["", "## Variant head-to-head (settled)", "",
                  "| Variant | N | win% | ask | net EV | sigma | tot$ |",
                  "|---------|---|------|-----|--------|-------|------|"]
        for v in ("base", "confirmed"):
            vs = _stat([r for r in settled if r.get("variant", "base") == v])
            if vs:
                n2, w2, ak2, ev2, ed2, sg2, tot2 = vs
                lines.append(f"| {v} | {n2} | {w2:.0f}% | {ak2:.0f} | {ev2:+.1f}c | "
                             f"{sg2:.1f} | ${tot2:+.2f} |")
            else:
                lines.append(f"| {v} | 0 | – | – | – | – | – |")
        lines.append("\n_confirmed accrues from 6/26; base carries the prior history. "
                     "Watch whether confirmed's net EV pulls clear of base as N grows._")
    # Forward split (added 6/14): test the "west + hot days" edge hypothesis on live OOS.
    # region from the city's median peak hour; temp regime from running_max_f at signal.
    if settled:
        def _region(c):
            h = PEAK_HOUR.get(c, AFTERNOON_UTC_H)
            return "west" if h >= 20 else ("central" if h == 19 else "east")

        def _split(label, sub):
            ss = _stat(sub)
            if ss:
                n2, w2, ak2, ev2, ed2, sg2, tot2 = ss
                lines.append(f"- {label}: **{n2}** · win {w2:.0f}% · EV **{ev2:+.1f}c** · "
                             f"{sg2:.1f} sigma · tot ${tot2:+.2f}")

        lines += ["", "## Where's the edge? (settled only — forward test of west+hot hypothesis)", ""]
        for rg in ("west", "central", "east"):
            _split(f"{rg} cities", [r for r in settled if _region(r["city"]) == rg])
        for lab, lo, hi in (("mild <85F", 0, 85), ("hot 85-95F", 85, 95), ("scorch 95F+", 95, 999)):
            _split(lab, [r for r in settled if lo <= r.get("running_max_f", 0) < hi])
        _split("WEST & HOT (>=85F)",
               [r for r in settled if _region(r["city"]) == "west" and r.get("running_max_f", 0) >= 85])
    if settled or pending:
        lags = [r["decision_lag_min"] for r in rows if r.get("decision_lag_min") is not None]
        if lags:
            lines.append(f"- decision lag (signal ob -> fire): median **{st.median(lags):.0f} min**")
        lines += ["", "| Date | City | Var | Bucket | Ask | Lag(m) | Result | Net¢ |",
                  "|------|------|-----|--------|-----|--------|--------|------|"]
        for r in sorted(rows, key=lambda x: (x["date"], x["city"], x.get("variant", "base"))):
            res = "pend" if r.get("won") is None else ("WIN" if r["won"] else "loss")
            net = "" if r.get("net_cents") is None else f"{r['net_cents']:+}"
            lines.append(f"| {r['date']} | {r['city']} | {r.get('variant', 'base')[:4]} | "
                         f"{r['floor']}-{r['cap']} | {r['ask']} | "
                         f"{r.get('decision_lag_min', '')} | {res} | {net} |")
    SCORE.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    rows = load_ledger()
    settled = settle_pending(rows)
    fired = scan(rows)
    save_ledger(rows)
    write_scoreboard(rows)
    print(f"[realtime_peak_paper] fired {fired}, settled {settled}, total {len(rows)}")


if __name__ == "__main__":
    main()
