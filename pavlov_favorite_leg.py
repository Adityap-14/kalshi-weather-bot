"""
pavlov_favorite_leg.py

Forward test of the FAVORITE-LEG-ONLY refinement of Pavlov's box picks.

Investigation (2026-06-14): Pavlov's two-leg box is ~break-even (-0.2c/box on 41
archived picks), but the value lives entirely in the FAVORITE (higher-priced) leg.
Buying only that bucket and skipping the cheap longshot hedge was +2.5c/bet, while
the longshot leg alone was -5.3c (a net drag). When the box wins it's the favorite
leg ~3 of 4 times. This logger settles that variant forward, out-of-sample.

Method (read-only, $0): for each settled day, take the FIRST same-day TAKE per city
from pavlov-agent.jsonl (ticker-dated to that day, so evening next-day picks don't
contaminate), pick the favorite leg (highest live ask), and settle it as a single-
bucket paper buy at that ask vs Kalshi's public YES bucket. Fee = 10% of winning
margin (Pavlov convention). No orders, no auth. Reuses pavlov_agent_settle helpers.

Outputs:
  C:\\Reports\\PurpleSalmon\\pavlov-favorite-leg.jsonl
  C:\\Reports\\PurpleSalmon\\pavlov-favorite-leg-scoreboard.md
"""
from __future__ import annotations

import json
import sys
from datetime import date, datetime

import pavlov_agent_settle as pas

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

ROOT = pas.REPORTS_ROOT
LEDGER = ROOT / "pavlov-favorite-leg.jsonl"
SCORE = ROOT / "pavlov-favorite-leg-scoreboard.md"
FEE_RATE = 0.10
_MON = {"JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6,
        "JUL": 7, "AUG": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DEC": 12}


def _ticker_date(ticker: str):
    try:
        c = ticker.split("-")[1]                       # e.g. 26JUN13
        return date(2000 + int(c[:2]), _MON[c[2:5]], int(c[5:]))
    except Exception:
        return None


def _ask(leg: dict):
    return leg.get("live_ask_cents") or leg.get("entry_cents")


def _net(hit: bool, ask) -> int | None:
    if ask is None:
        return None
    gross = 100 - ask
    return gross - round(FEE_RATE * gross) if hit else -ask


def _first_same_day_take_per_city(day_dir, d: date) -> dict:
    """{city: take} using each city's earliest TAKE whose ticker is dated to d."""
    p = day_dir / "pavlov-agent.jsonl"
    out: dict[str, dict] = {}
    if not p.exists():
        return out
    for line in p.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            snap = json.loads(line)
        except Exception:
            continue
        for t in snap.get("takes", []):
            legs = t.get("legs") or []
            if not legs or _ticker_date(legs[0].get("ticker", "")) != d:
                continue
            out.setdefault(t["city"], t)            # earliest run wins
    return out


def _settled_keys() -> set:
    keys = set()
    if LEDGER.exists():
        for ln in LEDGER.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(ln)
                keys.add((r["date"], r["city"]))
            except Exception:
                pass
    return keys


def settle_new() -> int:
    today = date.today()
    done = _settled_keys()
    rows = []
    for dd in sorted(p for p in ROOT.glob("2026-*") if p.is_dir()):
        try:
            d = datetime.strptime(dd.name, "%Y-%m-%d").date()
        except ValueError:
            continue
        if d >= today:
            continue
        for city, t in _first_same_day_take_per_city(dd, d).items():
            if (dd.name, city) in done:
                continue
            series = pas.CITY_SERIES.get(city)
            if not series:
                continue
            yb = pas.winning_bucket(series, d)
            if yb is None:
                continue                            # not settled yet — retry next run
            fav = sorted(t["legs"], key=lambda l: -(_ask(l) or 0))[0]
            ask = _ask(fav)
            hit = pas.leg_hits(fav, yb[0], yb[1])
            rows.append({
                "date": dd.name, "city": city,
                "fav_bucket": f"{fav.get('floor_f')}-{fav.get('ceiling_f')}",
                "fav_ask": ask, "won": hit, "net_cents": _net(hit, ask),
                "box_cost": t.get("real_box_ask_cents") or t.get("box_cost_cents"),
                "confidence": t.get("confidence_pct"),
            })
    if rows:
        with LEDGER.open("a", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r) + "\n")
    return len(rows)


def write_scoreboard() -> None:
    rows = []
    if LEDGER.exists():
        for ln in LEDGER.read_text(encoding="utf-8").splitlines():
            try:
                rows.append(json.loads(ln))
            except Exception:
                pass
    rows = [r for r in rows if r.get("net_cents") is not None]
    n = len(rows)
    L = ["# Pavlov FAVORITE-LEG-ONLY — Forward Scoreboard (OOS)", "",
         f"Generated {datetime.now().isoformat(timespec='seconds')}  ·  settled {n}", "",
         "**$0 forward test.** Buy ONLY Pavlov's favorite (highest-priced) bucket from "
         "each first same-day pick; skip the cheap longshot leg. Settled vs the Kalshi YES "
         "bucket, fee 10% of winning margin. Archive baseline (N=41): favorite-leg "
         "**+2.5c/bet** vs the full box **-0.2c**, longshot leg -5.3c.", ""]
    if n:
        wins = sum(1 for r in rows if r["won"])
        ev = sum(r["net_cents"] for r in rows) / n
        ask = sum(r["fav_ask"] for r in rows) / n
        tot = sum(r["net_cents"] for r in rows) / 100
        L.append(f"- **{n}** bets  ·  win **{100 * wins / n:.0f}%**  ·  avg ask {ask:.0f}c  "
                 f"·  net EV **{ev:+.1f}c/bet**  ·  total **${tot:+.2f}**")
        L += ["", "## By favorite-leg price band", ""]
        for lo, hi, lab in [(0, 50, "cheap fav (<50c)"), (50, 80, "mid (50-80c)"),
                            (80, 101, "locked (>=80c)")]:
            b = [r for r in rows if lo <= r["fav_ask"] < hi]
            if b:
                w = sum(1 for r in b if r["won"])
                L.append(f"- {lab}: {len(b)} · win {100 * w / len(b):.0f}% · "
                         f"EV {sum(r['net_cents'] for r in b) / len(b):+.1f}c")
        L += ["", "| Date | City | Fav bucket | Ask | Result | Net¢ |",
              "|------|------|-----------|-----|--------|------|"]
        for r in sorted(rows, key=lambda x: (x["date"], x["city"])):
            L.append(f"| {r['date']} | {r['city']} | {r['fav_bucket']} | {r['fav_ask']} | "
                     f"{'WIN' if r['won'] else 'loss'} | {r['net_cents']:+} |")
    SCORE.write_text("\n".join(L) + "\n", encoding="utf-8")


def main() -> int:
    n = settle_new()
    write_scoreboard()
    print(f"[pavlov_favorite_leg] settled {n} new -> {SCORE}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
