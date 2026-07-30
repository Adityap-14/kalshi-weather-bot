"""Evening recap to Telegram: balance, today's realized P&L, each APPROVED
pick's hit/miss, and which picks the watchdog flagged. Wired to the 22:00
nightly task so it sends once a day. Read-only — no orders."""
from __future__ import annotations

import calendar
import json
from datetime import date
from pathlib import Path

from kalshi_auth import KalshiClient
from kalshi_live_prices import CITY_TO_SERIES
from replay import fetch_settlements
from notify import send

REPORTS = Path(r"C:\Reports\PurpleSalmon")


def _load(p: Path) -> dict:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _event(city: str, day: str) -> str | None:
    s = CITY_TO_SERIES.get(city)
    if not s:
        return None
    y, m, d = day.split("-")
    return f"{s}-{y[2:]}{calendar.month_abbr[int(m)].upper()}{int(d):02d}"


def main() -> int:
    day = date.today().isoformat()
    td = REPORTS / day

    try:
        bal = (KalshiClient().get_balance() or {}).get("balance_dollars")
    except Exception:
        bal = "?"

    realized = None
    bh = REPORTS / "balance-history.jsonl"
    if bh.exists():
        rows = [json.loads(l) for l in bh.read_text(encoding="utf-8").splitlines() if l.strip()]
        today = [r for r in rows if str(r.get("ts", "")).startswith(day)]
        if today:
            realized = today[-1].get("realized_today")

    head = f"📊 DAILY RECAP — {day}\nBalance: ${bal}"
    if isinstance(realized, (int, float)):
        head += f"  (today {realized:+.2f})"
    lines = [head]

    picks = [p for p in _load(td / "decisions.json").get("positions", [])
             if (p.get("pdf_status") or "").upper() == "APPROVED"]
    settle_cache: dict[str, dict] = {}
    for p in picks:
        city = p["city"]
        mpf = p.get("momentum_primary_leg_floor_f")
        leg = f"{int(mpf)}-{int(mpf) + 1}" if mpf is not None else "?"
        res = "•"
        evt = _event(city, day)
        if evt and mpf is not None:
            if evt not in settle_cache:
                settle_cache[evt] = fetch_settlements(evt)
            for tkr, sv in settle_cache[evt].items():
                if tkr.endswith(f"-B{float(mpf) + 0.5}") and sv is not None:
                    res = "✓ HIT" if sv == 10000 else "✗ miss"
                    break
            else:
                res = "… pending"
        lines.append(f"{res}  {city} {p.get('box_floor_f')}-{p.get('box_ceiling_f')} (leg {leg})")
    if not picks:
        lines.append("(no approved picks today)")

    wa = REPORTS / "watchdog-alerts.jsonl"
    flagged = set()
    if wa.exists():
        for l in wa.read_text(encoding="utf-8").splitlines():
            try:
                e = json.loads(l)
                if e.get("date") == day:
                    flagged.add(e.get("city"))
            except Exception:
                pass
    if flagged:
        lines.append("⚠️ watchdog flagged today: " + ", ".join(sorted(flagged)))

    msg = "\n".join(lines)
    print(msg)
    send(msg)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
