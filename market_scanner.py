"""Market-scanner probe — model-free structural mispricing finder across ALL open
Kalshi markets (not just weather). READ-ONLY.

There is NO ground-truth model for arbitrary event markets (politics, crypto,
econ), so this does NOT guess "fair value." It flags only mispricings that the
MATH forces to be wrong, net of fees:

  1. YES+NO arb        : yes_ask + no_ask < 100 - fees  -> buy both, guaranteed 100.
  2. Crossed book      : yes_bid >= yes_ask (or no side) -> locked/stale book.
  3. ME underround     : a mutually-exclusive event whose legs' yes_ask sum < 100
                         - fees -> buy every YES, exactly one pays 100.
  (overround Sum(yes_bid) > 100 is flagged as info — harder to execute.)

These are where THIN markets actually leak (bots ignore low volume). Output is
sorted by net edge and annotated with liquidity so you can judge fillability.

Persistence: every flagged gap is appended to market-gaps.jsonl with a timestamp.
Re-runs accumulate, and the report shows how many runs each gap has survived — a
gap seen once is usually a stale quote; one that PERSISTS across runs is real.

CAVEATS (read before trusting any row):
  - Apparent edge is usually a one-sided/stale quote with tiny size, or fee-eaten.
  - ME underround assumes the legs are EXHAUSTIVE (a complete partition). Kalshi
    ME events usually are, but verify (a missing "other" leg breaks it).
  - Require real size + persistence before believing it's money.

Report: C:\\Reports\\PurpleSalmon\\market-scanner-report.md
Ledger: C:\\Reports\\PurpleSalmon\\market-gaps.jsonl
"""
from __future__ import annotations
import sys, json, math, datetime as dt
from pathlib import Path

import requests

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

API = "https://api.elections.kalshi.com/trade-api/v2"
REPORTS = Path(r"C:\Reports\PurpleSalmon")
REPORT = REPORTS / "market-scanner-report.md"
LEDGER = REPORTS / "market-gaps.jsonl"

MIN_EDGE_C = 2          # net cents after fees to flag
MIN_SIZE = 1            # require quoted size on both legs of an arb
MAX_PAGES = 60          # safety cap on pagination
# A real ME underround is an EXHAUSTIVE partition slightly underpriced -> its
# leg-asks sum NEAR 100. A sum far below this just means the listed legs are all
# longshots in a bigger (non-exhaustive) field = NOT an arb. This is the single
# most important false-positive filter.
EXHAUSTIVE_MIN_SUM = 85

_s = requests.Session()
_s.headers["Accept"] = "application/json"


def cents(v):
    """'0.1400' dollars-string -> 14 cents int, else None."""
    try:
        return round(float(v) * 100)
    except (TypeError, ValueError):
        return None


def fee_c(price_c: int) -> int:
    """Kalshi trading fee (cents) for one contract bought at price_c."""
    if price_c is None:
        return 0
    p = price_c / 100.0
    return math.ceil(7.0 * p * (1.0 - p))


def fp(v):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return 0


def fetch_events() -> list:
    out, cursor, pages = [], None, 0
    while pages < MAX_PAGES:
        params = {"limit": 200, "status": "open", "with_nested_markets": "true"}
        if cursor:
            params["cursor"] = cursor
        try:
            r = _s.get(f"{API}/events", params=params, timeout=30)
        except requests.RequestException:
            break
        if r.status_code != 200:
            break
        j = r.json()
        out.extend(j.get("events", []) or [])
        cursor = j.get("cursor")
        pages += 1
        if not cursor:
            break
    return out


def scan_event(ev: dict) -> list:
    gaps = []
    cat = ev.get("category")
    etk = ev.get("event_ticker")
    title = (ev.get("title") or "")[:70]
    me = bool(ev.get("mutually_exclusive"))
    mks = [m for m in (ev.get("markets") or []) if m.get("status") == "active"]

    # --- per-market: YES+NO arb + crossed book ---
    for m in mks:
        ya, yb = cents(m.get("yes_ask_dollars")), cents(m.get("yes_bid_dollars"))
        na = cents(m.get("no_ask_dollars"))
        ysz = fp(m.get("yes_ask_size_fp")); bsz = fp(m.get("yes_bid_size_fp"))
        vol = fp(m.get("volume_fp")); oi = fp(m.get("open_interest_fp"))
        # 1. YES+NO buy-both arb
        if ya is not None and na is not None and 0 < ya < 100 and 0 < na < 100:
            net = 100 - ya - na - fee_c(ya) - fee_c(na)
            if net >= MIN_EDGE_C and ysz >= MIN_SIZE:
                gaps.append({"type": "yes_no_arb", "event": etk, "ticker": m.get("ticker"),
                             "category": cat, "title": title, "net_c": net,
                             "detail": f"yes_ask {ya}c + no_ask {na}c", "vol24_oi": f"{vol}/{oi}"})
        # 2. crossed book — STRICT (bid > ask = genuine cross/arb; bid==ask is just
        # a zero-spread locked book, no edge, so it's excluded).
        if ya is not None and yb is not None and yb > ya and 0 < ya < 100:
            gaps.append({"type": "crossed_book", "event": etk, "ticker": m.get("ticker"),
                         "category": cat, "title": title, "net_c": yb - ya,
                         "detail": f"yes_bid {yb}c > yes_ask {ya}c", "vol24_oi": f"{vol}/{oi}"})

    # --- event-level: mutually-exclusive sum arb ---
    if me and len(mks) >= 2:
        asks = [cents(m.get("yes_ask_dollars")) for m in mks]
        bids = [cents(m.get("yes_bid_dollars")) for m in mks]
        if all(a is not None and 0 < a < 100 for a in asks):
            sum_ask = sum(asks)
            fees = sum(fee_c(a) for a in asks)
            net = 100 - sum_ask - fees
            # Only plausibly-exhaustive partitions (sum near 100) can be a real arb;
            # net must clear the per-leg fee drag (which scales with leg count).
            if net >= MIN_EDGE_C and sum_ask >= EXHAUSTIVE_MIN_SUM:
                gaps.append({"type": "ME_underround", "event": etk, "ticker": f"({len(mks)} legs)",
                             "category": cat, "title": title, "net_c": net,
                             "detail": f"sum(yes_ask)={sum_ask}c over {len(mks)} legs, fees {fees}c "
                                       f"(verify exhaustive)",
                             "vol24_oi": ""})
        if all(b is not None for b in bids):
            sum_bid = sum(bids)
            if sum_bid > 100 + MIN_EDGE_C:
                gaps.append({"type": "ME_overround_info", "event": etk, "ticker": f"({len(mks)} legs)",
                             "category": cat, "title": title, "net_c": sum_bid - 100,
                             "detail": f"sum(yes_bid)={sum_bid}c > 100 (sell-side; harder to execute)",
                             "vol24_oi": ""})
    return gaps


def persistence_counts() -> dict:
    """How many prior distinct run-timestamps each (type, event, ticker) appeared in."""
    seen = {}
    if LEDGER.exists():
        for ln in LEDGER.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(ln)
            except json.JSONDecodeError:
                continue
            k = (r.get("type"), r.get("event"), r.get("ticker"))
            seen.setdefault(k, set()).add(r.get("run_ts"))
    return {k: len(v) for k, v in seen.items()}


def main():
    run_ts = dt.datetime.now().isoformat(timespec="seconds")
    prior = persistence_counts()
    print("[scanner] fetching open events…")
    evs = fetch_events()
    print(f"[scanner] {len(evs)} open events")

    gaps = []
    for ev in evs:
        gaps.extend(scan_event(ev))

    # attach persistence (prior runs + this one)
    for g in gaps:
        k = (g["type"], g["event"], g["ticker"])
        g["persist_runs"] = prior.get(k, 0) + 1
        g["run_ts"] = run_ts

    # append to ledger
    if gaps:
        with LEDGER.open("a", encoding="utf-8") as fh:
            for g in gaps:
                fh.write(json.dumps(g) + "\n")

    gaps.sort(key=lambda g: (-g["persist_runs"], -g["net_c"]))
    write_report(evs, gaps, run_ts)
    for g in gaps[:25]:
        print(f"[gap] {g['type']:<17} {g['category']:<12} net {g['net_c']:+}c "
              f"x{g['persist_runs']} runs  {g['ticker']}  {g['detail']}")
    print(f"[scanner] {len(gaps)} flags this run -> {REPORT}")


def write_report(evs, gaps, run_ts):
    cats = {}
    for e in evs:
        cats[e.get("category")] = cats.get(e.get("category"), 0) + 1
    by_type = {}
    for g in gaps:
        by_type[g["type"]] = by_type.get(g["type"], 0) + 1
    L = ["# Market-Scanner Probe — structural mispricings (model-free)", "",
         f"Run {run_ts}  ·  {len(evs)} open events scanned  ·  {len(gaps)} flags", "",
         "Model-free arbitrage detectors only (no fair-value guessing), net of Kalshi "
         "fees. **A gap seen on ONE run is usually a stale/one-sided quote — trust only "
         "rows that PERSIST across runs AND have real size.** ME_underround assumes the "
         "legs are an exhaustive partition; verify before believing.", "",
         f"- flags by type: {by_type or '(none)'}",
         f"- events by category: {dict(sorted(cats.items(), key=lambda x:-x[1]))}", "",
         "| Persist | Type | Category | Net¢ | Ticker / legs | Detail | vol24/OI |",
         "|---------|------|----------|------|---------------|--------|----------|"]
    for g in gaps[:80]:
        L.append(f"| x{g['persist_runs']} | {g['type']} | {g['category']} | {g['net_c']:+} | "
                 f"{g['ticker']} | {g['detail']} | {g.get('vol24_oi','')} |")
    if not gaps:
        L.append("| — | — | — | — | — | no structural gaps cleared the fee+edge bar | — |")
    L += ["", "_Re-run to grow the persistence count. A row at x3+ with nonzero size is "
          "worth a manual look; everything at x1 is noise until proven otherwise._"]
    REPORT.write_text("\n".join(L) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
