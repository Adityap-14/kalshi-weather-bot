"""Shadow-test candidate strategies against the raw baseline — NO real orders.

Run as a pipeline sub-step every tick. For each Maxwell-APPROVED pick, every
strategy logs the trade it WOULD make (city, leg, entry price) to
shadow-trades.jsonl, deduped one-per-strategy-per-city-per-day. shadow_score.py
settles them and ranks each strategy's edge vs 'raw_maxwell'. A strategy
graduates to live only when it beats raw with significance.

Strategies under test:
  raw_maxwell    — buy Maxwell's published primary leg at the live ask (the
                   current live-bot behavior; the BASELINE everything is measured against)
  nowcast        — midday: buy the bucket containing the LIVE consensus median
                   at the live ask (bets the intraday read beats his morning leg)
  terminal_lock  — late/post-peak: if cooling (high locked) buy the peak-so-far
                   bucket if it's still in the 50-94c convergence zone
"""
from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path

REPORTS = Path(r"C:\Reports\PurpleSalmon")
SHADOW_LOG = REPORTS / "shadow-trades.jsonl"


def _load(p: Path) -> dict:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _bucket_for_temp(markets: list[dict], t: float) -> dict | None:
    """The between-bucket whose [floor, cap) contains temp t."""
    for m in markets:
        if m.get("strike_type") != "between":
            continue
        f, c = m.get("floor_strike"), m.get("cap_strike")
        if f is not None and c is not None and float(f) <= t < float(c):
            return m
    return None


def _bucket_by_leg(markets: list[dict], floor_f, cap_f) -> dict | None:
    for m in markets:
        if (m.get("floor_strike") is not None and m.get("cap_strike") is not None
                and float(m["floor_strike"]) == float(floor_f)
                and float(m["cap_strike"]) == float(cap_f)):
            return m
    return None


def _tradeable_ask(m: dict | None) -> int | None:
    if not m:
        return None
    ask = m.get("yes_ask_cents")
    if ask is None or ask <= 0 or ask >= 100:
        return None
    return int(ask)


# --- strategies: (pick, city_markets, fc_city, hour) -> shadow trade dict | None ---
def strat_raw(pick, mkts, fc, hour):
    mpf = pick.get("momentum_primary_leg_floor_f")
    mpc = pick.get("momentum_primary_leg_ceiling_f")
    mpp = pick.get("momentum_primary_price_c")
    if mpf is None or mpc is None:
        return None
    m = _bucket_by_leg(mkts, mpf, mpc)
    ask = _tradeable_ask(m)
    if ask is None:
        return None
    if mpp is not None and ask > mpp + 5:  # price discipline (don't chase)
        return None
    return {"ticker": m["ticker"], "leg": f"{int(mpf)}-{int(mpc)}", "entry_c": ask}


def strat_nowcast(pick, mkts, fc, hour):
    if hour < 11:  # let the day develop
        return None
    med = (fc.get("consensus_peak_f") or {}).get("median_f")
    if med is None:
        return None
    m = _bucket_for_temp(mkts, float(med))
    ask = _tradeable_ask(m)
    if ask is None:
        return None
    return {"ticker": m["ticker"], "leg": f"{int(m['floor_strike'])}-{int(m['cap_strike'])}",
            "entry_c": ask, "nowcast_median": med}


def strat_terminal(pick, mkts, fc, hour):
    if hour < 15:
        return None
    obs = fc.get("station_obs") or {}
    peak, cur = obs.get("peak_so_far_f"), obs.get("temp_f")
    if peak is None or cur is None or not (cur < peak - 2):  # require cooling = high locked
        return None
    m = _bucket_for_temp(mkts, float(peak))
    if not m:
        return None
    ask = m.get("yes_ask_cents")
    if ask is None or ask < 50 or ask >= 95:  # convergence zone only
        return None
    return {"ticker": m["ticker"], "leg": f"{int(m['floor_strike'])}-{int(m['cap_strike'])}",
            "entry_c": int(ask), "peak_so_far": peak}


STRATEGIES = {"raw_maxwell": strat_raw, "nowcast": strat_nowcast, "terminal_lock": strat_terminal}


def _already(strategy: str, day: str, city: str) -> bool:
    if not SHADOW_LOG.exists():
        return False
    for line in SHADOW_LOG.read_text(encoding="utf-8").splitlines():
        try:
            e = json.loads(line)
        except Exception:
            continue
        if e.get("strategy") == strategy and e.get("date") == day and e.get("city") == city:
            return True
    return False


def main() -> int:
    day = date.today().isoformat()
    td = REPORTS / day
    decisions = _load(td / "decisions.json")
    forecast = _load(td / "forecast-check.json")
    kalshi = _load(td / "kalshi-prices.json")
    if not decisions or not kalshi:
        print("[shadow] missing decisions/kalshi for today — nothing to log")
        return 0
    hour = datetime.now().hour
    by_city = kalshi.get("by_city") or {}
    fcities = forecast.get("cities") or {}
    fired = 0
    for pick in decisions.get("positions") or []:
        if (pick.get("pdf_status") or "").upper() != "APPROVED":
            continue  # only shadow Maxwell's APPROVED universe (same as live)
        city = pick.get("city")
        mkts = (by_city.get(city) or {}).get("markets") or []
        fc = fcities.get(city) or {}
        for sname, sfn in STRATEGIES.items():
            if _already(sname, day, city):
                continue
            try:
                trade = sfn(pick, mkts, fc, hour)
            except Exception as e:
                trade = None
            if not trade:
                continue
            rec = {"ts": datetime.now().isoformat(timespec="seconds"), "date": day,
                   "strategy": sname, "city": city, **trade}
            with SHADOW_LOG.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec) + "\n")
            fired += 1
    print(f"[shadow] {day} hour={hour}: logged {fired} new shadow trades")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
