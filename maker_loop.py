"""maker_loop.py — capped LIVE maker accrual loop (slow $2 adverse-selection test).

Each run, during the active window, rests 1-contract post-only BIDs (bid+1c, front
of queue) on a few cheap/liquid mid-band weather buckets it does NOT already hold or
have resting. Appends each order to maker-probe.jsonl in the SAME shape maker_probe.py
uses, so the existing maker_probe_watch.py picks up fills -> Telegram ping + post-fill
drift logging with no extra wiring.

PURPOSE: accumulate ~100 real maker fills over time to measure post-fill drift /
adverse selection — the one thing the candle backtest is blind to. With ~$2 this
accrues only a handful of fills per day (capital is tied up until settlement), so it's
the slow path: weeks to a real N. It does NOT decide anything per-run.

HARD CAPS (safety):
  COUNT=1 per order · post_only=True (maker only, can never cross/take) ·
  MAX_PRICE_C=40 · MIN_BID=10 · MIN_SPREAD=2 · MIN_DEPTH=20 ·
  never place if price > available balance (keeps a small buffer) ·
  MAX_NEW_PER_RUN caps new orders per run · skips tickers already held/resting.
Self-gates to the 18-24 UTC active window. Read the caps before scheduling.
"""
from __future__ import annotations
import datetime as dt, json, os, uuid, sys
import pavlov_agent_settle as pas, pavlov_agent_scraper as pscr
from structural_short_logger import top_of_book
from kalshi_auth import KalshiClient
import notify

COUNT = 1
MAX_PRICE_C = 40
MIN_BID = 10
MIN_SPREAD = 2
MIN_DEPTH = 20
MAX_NEW_PER_RUN = 4
BAL_BUFFER_C = 1            # never spend the last cent
WINDOW_UTC = (18, 24)      # active hours (settles/liquidity)
import paths
PROBE_LOG = str(paths.REPORTS / "maker-probe.jsonl")
ALERT_STATE = paths.REPORTS / "maker-loop-alert-state.json"


def _alert_once_per_day(msg: str) -> None:
    """Telegram-ping at most once per UTC day. Used to surface a STRUCTURAL
    failure (every order rejected) instead of letting the loop go silently
    dark — e.g. the Kalshi V1->V2 endpoint deprecation that produced 0 fills
    and 0 alerts for days."""
    today = dt.datetime.now(dt.timezone.utc).date().isoformat()
    try:
        st = json.loads(ALERT_STATE.read_text(encoding="utf-8")) if ALERT_STATE.exists() else {}
    except (OSError, ValueError):
        st = {}
    if st.get("last_alert_date") == today:
        return
    if notify.send(msg):
        st["last_alert_date"] = today
        try:
            ALERT_STATE.write_text(json.dumps(st), encoding="utf-8")
        except OSError:
            pass
CITY_SERIES = pas.CITY_SERIES

# OPT-IN A/B toggles (env). Default OFF = original behavior byte-for-byte (cheapest
# longshots 10-40c, tag "loop"). MAKER_SIGNAL_MODE=1 = prefer peak/Pavlov buckets, tag
# "loop_sig". MAKER_FAV_MODE=1 = bid the UNDERPRICED FAVORITES band (75-93c, per Whelan
# "Makers and Takers" + our own calibration: favorites win more than priced), tag
# "loop_fav". All write the same probe log so the drift scoreboard compares by source.
SIGNAL_MODE = os.environ.get("MAKER_SIGNAL_MODE") == "1"
FAV_MODE = os.environ.get("MAKER_FAV_MODE") == "1"
if FAV_MODE:
    BAND_LO, BAND_HI, SRC = 75, 93, "loop_fav"
elif SIGNAL_MODE:
    BAND_LO, BAND_HI, SRC = MIN_BID, MAX_PRICE_C, "loop_sig"
else:
    BAND_LO, BAND_HI, SRC = MIN_BID, MAX_PRICE_C, "loop"
SIGNAL_LEDGERS = ("realtime-peak-paper.jsonl", "pavlov-favorite-leg.jsonl")

# MARKET targeting (orthogonal A/B/C). weather (default) = single-city highs. macro =
# broad FX/rates (backtested ~half the adverse selection of weather). econ = sparse
# event contracts (CPI/jobs/Fed) — UNVALIDATED (no backtest data; months to accrue N).
MARKET = os.environ.get("MAKER_MARKET", "weather").lower()
MACRO_SERIES = [("EURUSD", "KXEURUSD"), ("USDJPY", "KXUSDJPY"), ("TNote", "KXTNOTED")]
ECON_SERIES: list[tuple[str, str]] = []   # discover live before arming; NOT backtested
if MARKET == "macro":
    TARGET_SERIES, SRC = MACRO_SERIES, "loop_macro"
elif MARKET == "econ":
    TARGET_SERIES, SRC = ECON_SERIES, "loop_econ"
else:
    TARGET_SERIES = list(CITY_SERIES.items())


def signal_tickers(days: list[dt.date]) -> set[str]:
    """Tickers the peak detector / Pavlov favored for these days. Best-effort: any read
    error just yields an empty set so the loop falls back to plain cheapest-first."""
    want = {d.isoformat() for d in days}
    out: set[str] = set()
    for name in SIGNAL_LEDGERS:
        p = paths.REPORTS / name
        if not p.exists():
            continue
        try:
            for ln in p.read_text(encoding="utf-8").splitlines():
                if not ln.strip():
                    continue
                r = json.loads(ln)
                if r.get("date") in want and r.get("ticker"):
                    out.add(r["ticker"])
        except (OSError, ValueError):
            continue
    return out


def held_or_resting(c: KalshiClient) -> set[str]:
    """Tickers we already have a position in or a resting order on — never double up."""
    have: set[str] = set()
    pos = c.get_positions() or {}
    for p in pos.get("market_positions") or []:
        try:
            if float(p.get("position_fp") or p.get("position") or 0):
                have.add(p["ticker"])
        except (TypeError, ValueError):
            pass
    orders = c.get_orders(status="resting") or {}
    for o in orders.get("orders") or []:
        if o.get("ticker"):
            have.add(o["ticker"])
    return have


def candidates(days: list[dt.date]) -> list[tuple[str, str, int, int, float]]:
    """(city, ticker, bid, ask, depth) for liquid mid-band between-buckets."""
    out = []
    for city, series in TARGET_SERIES:
        for day in days:
            try:
                mkts = pscr._live_event_markets(series, day)
            except Exception:
                continue
            for m in mkts or []:
                if (m.get("strike_type") != "between" or m.get("floor_strike") is None
                        or m.get("status") != "active"):
                    continue
                bid, ask, depth = top_of_book(m["ticker"])
                if bid is None or ask is None or depth is None:
                    continue
                if (BAND_LO <= bid <= BAND_HI - 1 and (ask - bid) >= MIN_SPREAD
                        and depth >= MIN_DEPTH):
                    out.append((city, m["ticker"], bid, ask, depth))
    return out


def main() -> int:
    now = dt.datetime.now(dt.timezone.utc)
    if not (WINDOW_UTC[0] <= now.hour < WINDOW_UTC[1]):
        print(f"[loop] {now:%H:%M} UTC outside window {WINDOW_UTC} — no orders")
        return 0
    c = KalshiClient()
    bal = int((c.get_balance() or {}).get("balance", 0))
    print(f"[loop] balance {bal}c")
    if bal <= BAND_LO + BAL_BUFFER_C:
        print(f"[loop:{SRC}] balance {bal}c too low for band {BAND_LO}-{BAND_HI}c — waiting")
        return 0
    have = held_or_resting(c)
    days = [now.date(), now.date() + dt.timedelta(days=1)]
    cands = [x for x in candidates(days) if x[1] not in have]
    if FAV_MODE:                            # favorites variant: highest-price (most favored) first
        cands.sort(key=lambda x: -x[2])
        print(f"[loop:{SRC}] favorites band {BAND_LO}-{BAND_HI}c, {len(cands)} candidates")
    elif SIGNAL_MODE:                       # signal variant: peak/Pavlov buckets first
        sig = signal_tickers(days)
        cands.sort(key=lambda x: (x[1] not in sig, x[2]))
        print(f"[loop:{SRC}] {sum(1 for x in cands if x[1] in sig)}/{len(cands)} candidates signal-favored")
    else:
        cands.sort(key=lambda x: x[2])      # cheapest first (more fills per $)
    placed = 0
    attempted = 0
    for city, tk, bid, ask, depth in cands:
        if placed >= MAX_NEW_PER_RUN:
            break
        price = bid + 1
        if price >= ask or price > BAND_HI or price > bal - BAL_BUFFER_C:
            continue
        body = {"ticker": tk, "client_order_id": str(uuid.uuid4()), "side": "yes",
                "type": "limit", "action": "buy", "yes_price": price, "count": COUNT,
                "post_only": True}
        attempted += 1
        resp = c.place_order(body)
        ok = bool(resp and (resp.get("order") or {}).get("order_id"))
        print(f"[loop] {'PLACED' if ok else 'REJECT'} {city} {tk.split('-')[-1]} "
              f"bid{bid}/ask{ask} -> BUY {COUNT}@{price}c  {('' if ok else json.dumps(resp))[:160]}")
        if ok:
            with open(PROBE_LOG, "a", encoding="utf-8") as f:
                f.write(json.dumps({
                    "ts": now.isoformat(timespec="seconds"), "city": city, "ticker": tk,
                    "price": price, "entry_bid": bid, "entry_ask": ask,
                    "entry_depth": depth, "src": SRC, "order": resp}) + "\n")
            placed += 1
            bal -= price                    # approximate reservation
    print(f"[loop] placed {placed} new bid(s); {len(cands)} candidates, balance ~{bal}c")
    if placed == 0 and attempted >= 3:
        # Every order attempt was rejected by the API — structural break
        # (e.g. an endpoint/schema deprecation), not a benign no-fill.
        _alert_once_per_day(
            f"⚠️ maker loop[{SRC}]: {attempted} order attempts, 0 placed "
            f"— all REJECTED by Kalshi. Likely API change; check journalctl "
            f"-u purple-maker-loop. balance {bal}c")
    return 0


if __name__ == "__main__":
    sys.exit(main())
