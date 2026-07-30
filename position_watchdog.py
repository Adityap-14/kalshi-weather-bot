"""position_watchdog.py — mid-day "something's off" monitor.

Each pipeline tick, checks today's APPROVED picks for DIVERGENCE from the
morning plan and flags it in plain language. It does NOT trade — it's a guard
dog, not a fortune teller. Reactions are handled by Maxwell's playbook-exit +
the fast-stop; this just surfaces "this pick is going sideways" so you (or the
bot) can act.

Catches:
  - temp tracking BELOW the box (won't reach the floor)
  - temp OVERSHOT the box (peak above ceiling)
  - forecast sources DISAGREE (wide spread)
  - the market repriced AWAY from your pick's leg (favors a different bucket)
  - storm/rain conditions that could cap the high

Output: <date>/watchdog.md (live current state, overwritten each tick)
        watchdog-alerts.jsonl (history; appended only when a city's alert set changes)
"""
from __future__ import annotations

import json
import sys
from datetime import date, datetime
from pathlib import Path

REPORTS = Path(r"C:\Reports\PurpleSalmon")
ALERTS_LOG = REPORTS / "watchdog-alerts.jsonl"
SPREAD_FLAG_F = 3.0          # sources disagree if consensus spread exceeds this
FAVORITE_BID_C = 50          # a different bucket "owns" the day if its bid >= this


def _load(p: Path) -> dict:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _market_favorite(markets: list[dict]):
    """(floor, cap, bid) of the between-bucket with the highest yes_bid — i.e.
    where the market currently thinks the high lands."""
    best = None
    for m in markets:
        if m.get("strike_type") != "between":
            continue
        bid = m.get("yes_bid_cents")
        if bid is None:
            continue
        if best is None or bid > best[2]:
            best = (m.get("floor_strike"), m.get("cap_strike"), bid)
    return best


def check_pick(pick: dict, fc: dict, markets: list[dict]) -> list[str]:
    """Plain-language alerts for one pick, or [] if on track."""
    bf, bc = pick.get("box_floor_f"), pick.get("box_ceiling_f")
    obs = fc.get("station_obs") or {}
    cons = fc.get("consensus_peak_f") or {}
    hourly = fc.get("nws_hourly_next_6h") or {}
    cur, peak = obs.get("temp_f"), obs.get("peak_so_far_f")
    med, spread = cons.get("median_f"), cons.get("spread_f")
    next6 = hourly.get("next_6h_max_f")
    alerts: list[str] = []

    # Projected high = best available estimate of where today lands.
    proj_vals = [x for x in (next6, med, peak) if x is not None]
    proj = max(proj_vals) if proj_vals else None

    if bf is not None and proj is not None and proj < bf - 1:
        alerts.append(f"tracking BELOW box — projected high ~{proj:.0f}°F vs box floor {bf}°F "
                      f"(now {cur}°F, peak so far {peak}°F)")
    if bc is not None and peak is not None and peak > bc + 1:
        alerts.append(f"OVERSHOT box — peak already {peak}°F, above ceiling {bc}°F")
    if spread is not None and spread > SPREAD_FLAG_F:
        alerts.append(f"forecast sources DISAGREE — spread {spread}°F (median {med}°F)")

    mpf = pick.get("momentum_primary_leg_floor_f")
    fav = _market_favorite(markets)
    if (mpf is not None and fav and fav[0] is not None
            and float(fav[0]) != float(mpf) and fav[2] >= FAVORITE_BID_C):
        alerts.append(f"market REPRICED AWAY — now favors {int(fav[0])}-{int(fav[1])} "
                      f"(bid {fav[2]}¢), not your {int(mpf)}-{int(mpf)+1} leg")

    conds = (obs.get("conditions") or "").lower()
    if any(w in conds for w in ("storm", "thunder", "rain")):
        alerts.append(f"weather: '{obs.get('conditions')}' — could cap the high")
    return alerts


def _last_logged(city: str, day: str) -> list[str] | None:
    if not ALERTS_LOG.exists():
        return None
    last = None
    for line in ALERTS_LOG.read_text(encoding="utf-8").splitlines():
        try:
            e = json.loads(line)
        except Exception:
            continue
        if e.get("date") == day and e.get("city") == city:
            last = e.get("alerts")
    return last


def main() -> int:
    day = date.today().isoformat()
    td = REPORTS / day
    dec = _load(td / "decisions.json")
    if not dec:
        print("[watchdog] no decisions for today — nothing to watch")
        return 0
    fcities = (_load(td / "forecast-check.json").get("cities") or {})
    by_city = (_load(td / "kalshi-prices.json").get("by_city") or {})

    lines = [f"# Watchdog — {day} (as of {datetime.now():%H:%M})", ""]
    any_off = False
    for pick in dec.get("positions") or []:
        if (pick.get("pdf_status") or "").upper() != "APPROVED":
            continue
        city = pick["city"]
        alerts = check_pick(pick, fcities.get(city) or {}, (by_city.get(city) or {}).get("markets") or [])
        box = f"{pick.get('box_floor_f')}-{pick.get('box_ceiling_f')}"
        if alerts:
            any_off = True
            lines.append(f"## ⚠️ {city} (box {box})")
            lines += [f"- {a}" for a in alerts]
            lines.append("")
            if _last_logged(city, day) != alerts:  # only log + notify on change
                with ALERTS_LOG.open("a", encoding="utf-8") as f:
                    f.write(json.dumps({"ts": datetime.now().isoformat(timespec="seconds"),
                                        "date": day, "city": city, "box": box, "alerts": alerts}) + "\n")
                # Telegram alert removed 2026-06-14 (user request): these PC-bound
                # spread / position-disagreement pings stop here. The watchdog still
                # records them to ALERTS_LOG + watchdog.md for the dashboard.
        else:
            lines.append(f"## ✓ {city} (box {box}) — on track\n")
    if not any_off:
        lines.append("_All approved picks on track._")
    (td / "watchdog.md").write_text("\n".join(lines), encoding="utf-8")
    sys.stdout.buffer.write(("\n".join(lines) + "\n").encode("utf-8"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
