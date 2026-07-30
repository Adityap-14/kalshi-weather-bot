"""maker_drift_score.py — the verdict instrument for the live maker probe. READ-ONLY.

Aggregates post-fill drift across ALL maker fills (manual probe + loop) into the one
number that decides the adverse-selection question:

  mean post-fill drift  <0 = filled bids systematically drop = PICKED OFF (slow-maker
  edge dead, the Polymarket lesson) ; ~0 = clean spread capture ; >0 = favorable.

For each FILLED order it compares the fill price to the post-fill mark from the drift
log: the FIRST post-fill observation (immediate adverse selection) and the LATEST
(drift toward settlement). Reports both the realizable bid-drift (what you could sell
into) and the fairer mid-drift, plus fill rate and a breakdown by price band / source.

ONE fill is noise; the decision is the MEAN over ~50+ fills. This script just keeps the
running tally so you can watch it cross zero (or not).

Inputs (paths.REPORTS):  maker-probe.jsonl (orders)  +  maker-probe-drift.jsonl (marks)
Output:                  maker-drift-scoreboard.md
"""
from __future__ import annotations
import json, datetime as dt, math, statistics as st
import paths
import pavlov_agent_settle as pas

PROBE = paths.REPORTS / "maker-probe.jsonl"
DRIFT = paths.REPORTS / "maker-probe-drift.jsonl"
SCORE = paths.REPORTS / "maker-drift-scoreboard.md"
SETTLE_CACHE = paths.REPORTS / "maker-settle-cache.json"

_MON = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN",
        "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]


def _parse_ts(s):
    """ISO ts -> aware datetime (UTC), or None. Tolerant of trailing 'Z'."""
    if not isinstance(s, str):
        return None
    try:
        return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


def _event_date(ticker):
    """KXHIGHTDC-26JUN27-B83.5 -> date(2026, 6, 27); None if unparseable."""
    try:
        code = ticker.split("-")[1]
        return dt.date(2000 + int(code[:2]), _MON.index(code[2:5]) + 1, int(code[5:]))
    except (IndexError, ValueError):
        return None


def _settle_value(ticker, cache):
    """100 if `ticker` settled YES, 0 if NO, None if not settled / unknown.
    Kalshi PUBLIC settled markets (no auth), matched by exact ticker. Cached —
    a settled result never changes. Best-effort: any error returns None."""
    if ticker in cache:
        return cache[ticker]
    d = _event_date(ticker)
    if d is None:
        return None
    try:
        import time as _t
        r = pas._session.get(
            f"{pas.API}/markets",
            params={"series_ticker": ticker.split("-")[0], "status": "settled",
                    "min_close_ts": int(_t.mktime(d.timetuple())), "limit": 1000},
            timeout=25)
        if r.status_code != 200:
            return None
        for m in r.json().get("markets", []):
            if m.get("ticker") == ticker:
                res = m.get("result")
                val = 100 if res == "yes" else (0 if res == "no" else None)
                if val is not None:
                    cache[ticker] = val
                return val
    except Exception:
        return None
    return None


def _fee(price_c):
    """Kalshi trading fee for 1 contract at price_c cents, in cents
    (ceil(0.07 * P * (1-P)), P in dollars). Settlement is fee-free."""
    p = price_c / 100.0
    return math.ceil(7.0 * p * (1.0 - p))


def _sim_exit(fill_c, bids, settle, tp=None, stop=None):
    """Realized P&L (cents, net of fees) for a YES contract filled at fill_c,
    given the chronological post-fill BID series and settlement value (100/0/None).
    Take-profit / stop fire on the first bid crossing the level (sold into the
    bid as a taker -> exit fee); otherwise the position is held to settlement
    (no exit fee). Returns None only if it never triggers AND never settled."""
    entry_fee = _fee(fill_c)
    for b in bids:
        if b is None:
            continue
        if tp is not None and b >= fill_c + tp:
            return (b - fill_c) - entry_fee - _fee(b)
        if stop is not None and b <= fill_c - stop:
            return (b - fill_c) - entry_fee - _fee(b)
    if settle is None:
        return None
    return (settle - fill_c) - entry_fee


def _rows(p):
    if not p.exists():
        return []
    out = []
    for ln in p.read_text(encoding="utf-8").splitlines():
        if ln.strip():
            try:
                out.append(json.loads(ln))
            except json.JSONDecodeError:
                pass
    return out


def _oid(order_rec):
    try:
        return order_rec["order"]["order"]["order_id"]
    except (KeyError, TypeError):
        return None


def _mid(b, a):
    return (b + a) / 2.0 if isinstance(b, (int, float)) and isinstance(a, (int, float)) else None


def _band(px):
    if px < 30:
        return "cheap <30c"
    if px < 55:
        return "edge 30-55c"
    if px < 80:
        return "mid 55-80c"
    return "locked >=80c"


def build():
    orders = _rows(PROBE)
    drift = _rows(DRIFT)
    # map oid -> order meta (fill price = the resting price we bid)
    meta = {}
    for o in orders:
        oid = _oid(o)
        if oid:
            meta[oid] = {"city": o.get("city"), "ticker": o.get("ticker"),
                         "fill_px": o.get("price"), "src": o.get("src", "probe"),
                         "entry_ts": o.get("ts")}
    try:
        cache = json.loads(SETTLE_CACHE.read_text(encoding="utf-8")) if SETTLE_CACHE.exists() else {}
    except (OSError, ValueError):
        cache = {}
    # group post-fill marks per oid (filled=True only), keep chronological
    post = {}
    for d in drift:
        if not d.get("filled"):
            continue
        post.setdefault(d["oid"], []).append(d)
    for oid in post:
        post[oid].sort(key=lambda x: x.get("ts", ""))

    fills = []
    for oid, marks in post.items():
        m = meta.get(oid)
        if not m or m["fill_px"] is None:
            continue
        first, last = marks[0], marks[-1]
        fp = m["fill_px"]
        bids_post = [mk["bid"] for mk in marks if isinstance(mk.get("bid"), (int, float))]
        # time-to-fill: entry -> first observed-as-filled mark (20-min mark resolution)
        t0, t1 = _parse_ts(m.get("entry_ts")), _parse_ts(first.get("ts"))
        ttf_min = (t1 - t0).total_seconds() / 60.0 if (t0 and t1) else None
        # regime: entry hour (UTC) + days from entry to the bucket's settle date
        ed, ev = (t0.date() if t0 else None), _event_date(m["ticker"] or "")
        fills.append({
            **m, "oid": oid, "n_marks": len(marks), "bids_post": bids_post,
            "imm_bid_drift": (first["bid"] - fp) if isinstance(first.get("bid"), (int, float)) else None,
            "imm_mid_drift": (_mid(first.get("bid"), first.get("ask")) - fp)
                              if _mid(first.get("bid"), first.get("ask")) is not None else None,
            "last_mid_drift": (_mid(last.get("bid"), last.get("ask")) - fp)
                               if _mid(last.get("bid"), last.get("ask")) is not None else None,
            "mfe": (max(bids_post) - fp) if bids_post else None,   # max favorable (bid)
            "mae": (min(bids_post) - fp) if bids_post else None,   # max adverse (bid)
            "ttf_min": ttf_min,
            "entry_hour": t0.hour if t0 else None,
            "days_to_settle": (ev - ed).days if (ev and ed) else None,
            "settle": _settle_value(m["ticker"] or "", cache),
        })
    try:
        SETTLE_CACHE.write_text(json.dumps(cache), encoding="utf-8")
    except OSError:
        pass

    n_orders = len(meta)
    n_fills = len(fills)
    fill_rate = (100.0 * n_fills / n_orders) if n_orders else 0.0

    def _mean(key, rows):
        vals = [r[key] for r in rows if r.get(key) is not None]
        return st.mean(vals) if vals else None

    def _fmt(v):
        return f"{v:+.2f}c" if v is not None else "n/a"

    def _med_ttf(rows):
        vals = [r["ttf_min"] for r in rows if r.get("ttf_min") is not None]
        if not vals:
            return "n/a"
        med = st.median(vals)
        return f"{med:.0f} min" if med < 120 else f"{med / 60:.1f} h"

    L = ["# Maker Probe — Post-Fill Drift Scoreboard (the adverse-selection verdict)", "",
         f"Generated {dt.datetime.now().isoformat(timespec='seconds')}", "",
         "**Decision rule.** Mean post-fill drift <0 = filled bids systematically drop = "
         "PICKED OFF (slow-maker dead). ~0 = clean spread capture. >0 = favorable. "
         "ONE fill is noise — judge the MEAN at N>=50.", "",
         f"- orders placed: **{n_orders}**  ·  filled: **{n_fills}**  ·  fill rate **{fill_rate:.0f}%**"]

    if n_fills:
        L += [f"- mean IMMEDIATE drift: bid {_fmt(_mean('imm_bid_drift', fills))} · "
              f"mid {_fmt(_mean('imm_mid_drift', fills))}  (first mark after fill)",
              f"- mean LATEST drift: mid {_fmt(_mean('last_mid_drift', fills))}  "
              f"(toward settlement)",
              f"- mean excursion (bid vs fill): MFE {_fmt(_mean('mfe', fills))} (favorable headroom) · "
              f"MAE {_fmt(_mean('mae', fills))} (adverse heat) — how much a take-profit could "
              f"capture vs how much a stop must survive",
              f"- median time-to-fill: {_med_ttf(fills)}"]
        if n_fills < 50:
            L.append(f"- ⚠️ N={n_fills} < 50 → still noise; not a verdict yet.")
        # by price band
        L += ["", "## By fill-price band", "",
              "| Band | N | imm mid | last mid |",
              "|------|---|---------|----------|"]
        bands = {}
        for r in fills:
            bands.setdefault(_band(r["fill_px"]), []).append(r)
        for b in ("cheap <30c", "edge 30-55c", "mid 55-80c", "locked >=80c"):
            rs = bands.get(b)
            if rs:
                L.append(f"| {b} | {len(rs)} | {_fmt(_mean('imm_mid_drift', rs))} | "
                         f"{_fmt(_mean('last_mid_drift', rs))} |")
        # by source
        L += ["", "## By source", "",
              "| Source | N | imm mid | last mid |",
              "|--------|---|---------|----------|"]
        srcs = {}
        for r in fills:
            srcs.setdefault(r["src"], []).append(r)
        for s, rs in sorted(srcs.items()):
            L.append(f"| {s} | {len(rs)} | {_fmt(_mean('imm_mid_drift', rs))} | "
                     f"{_fmt(_mean('last_mid_drift', rs))} |")
        # regime: by entry hour (adverse selection by time-of-day)
        L += ["", "## By entry hour (UTC)", "",
              "| Hour | N | imm mid | MFE | MAE |",
              "|------|---|---------|-----|-----|"]
        hours = {}
        for r in fills:
            if r.get("entry_hour") is not None:
                hours.setdefault(r["entry_hour"], []).append(r)
        for h in sorted(hours):
            rs = hours[h]
            L.append(f"| {h:02d}:00 | {len(rs)} | {_fmt(_mean('imm_mid_drift', rs))} | "
                     f"{_fmt(_mean('mfe', rs))} | {_fmt(_mean('mae', rs))} |")
        # regime: by days-to-settlement (same-day vs next-day buckets)
        L += ["", "## By days-to-settle", "",
              "| Days | N | imm mid | last mid |",
              "|------|---|---------|----------|"]
        dts = {}
        for r in fills:
            if r.get("days_to_settle") is not None:
                dts.setdefault(r["days_to_settle"], []).append(r)
        for d in sorted(dts):
            rs = dts[d]
            L.append(f"| {d} | {len(rs)} | {_fmt(_mean('imm_mid_drift', rs))} | "
                     f"{_fmt(_mean('last_mid_drift', rs))} |")

        # exit-policy simulation (settled fills only, so every policy resolves)
        sf = [r for r in fills if r.get("settle") is not None]

        def _policy(label, fn):
            vals = [v for v in (fn(r) for r in sf) if v is not None]
            if not vals:
                return f"| {label} | 0 | n/a | n/a |"
            return (f"| {label} | {len(vals)} | {st.mean(vals):+.2f}c | "
                    f"{100 * sum(1 for v in vals if v > 0) / len(vals):.0f}% |")

        L += ["", "## Exit-policy simulation", "",
              f"Replays each **settled** fill (N={len(sf)}) through alternative exits, "
              "net of round-trip Kalshi fees (take-profit/stop = sell into the bid as a "
              "taker + exit fee; hold = settlement, no exit fee). This is the data-driven "
              "answer to *would a take-profit beat holding?* — compare the means.", "",
              "| Policy | N | mean net | win% |",
              "|--------|---|----------|------|",
              _policy("hold to settle", lambda r: _sim_exit(r["fill_px"], r["bids_post"], r["settle"])),
              _policy("take-profit +5c", lambda r: _sim_exit(r["fill_px"], r["bids_post"], r["settle"], tp=5)),
              _policy("take-profit +10c", lambda r: _sim_exit(r["fill_px"], r["bids_post"], r["settle"], tp=10)),
              _policy("stop -10c", lambda r: _sim_exit(r["fill_px"], r["bids_post"], r["settle"], stop=10)),
              _policy("TP +10c / stop -10c",
                      lambda r: _sim_exit(r["fill_px"], r["bids_post"], r["settle"], tp=10, stop=10)),
              _policy("exit @ last bid",
                      lambda r: ((r["bids_post"][-1] - r["fill_px"]) - _fee(r["fill_px"])
                                 - _fee(r["bids_post"][-1])) if r["bids_post"] else None)]
        if len(sf) < 30:
            L.append(f"\n⚠️ only {len(sf)} settled fills — directional, not a verdict.")

        # per-fill detail
        L += ["", "## Fills", "",
              "| City | Bucket | Fill¢ | imm mid | last mid | MFE | MAE | t→fill | d→settle | settle | src |",
              "|------|--------|-------|---------|----------|-----|-----|--------|----------|--------|-----|"]
        for r in sorted(fills, key=lambda x: x["oid"]):
            bk = (r["ticker"] or "").split("-")[-1]
            ttf = f"{r['ttf_min']:.0f}m" if r.get("ttf_min") is not None else "n/a"
            sv = {100: "YES", 0: "NO"}.get(r.get("settle"), "open")
            L.append(f"| {r['city']} | {bk} | {r['fill_px']} | {_fmt(r['imm_mid_drift'])} | "
                     f"{_fmt(r['last_mid_drift'])} | {_fmt(r['mfe'])} | {_fmt(r['mae'])} | {ttf} | "
                     f"{r.get('days_to_settle')} | {sv} | {r['src']} |")
    else:
        L.append("- no fills yet — loop places only during 18-24 UTC (11am-5pm PDT).")

    SCORE.write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"[maker_drift_score] orders {n_orders}, fills {n_fills}, fill_rate {fill_rate:.0f}% -> {SCORE}")


if __name__ == "__main__":
    build()
