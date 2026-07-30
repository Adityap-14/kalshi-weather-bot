"""
pavlov_agent_settle.py

Forward-test scorer for the Pavlov AGENT-tab picks captured by
pavlov_agent_scraper.py. For every past day (date < today) it takes that day's
first TAKE snapshot (the morning, actionable picks) and settles each box play
against Kalshi's PUBLIC settlement (independent ground truth — no auth).

A box = YES on two adjacent buckets. It wins if the day's settled high lands in
either leg. Gross per box: win -> (100 - box_cost_cents); lose -> -box_cost.
A ~10% Kalshi fee on the winning margin is also reported (matches Pavlov's math).

Outputs:
  C:\\Reports\\PurpleSalmon\\pavlov-agent-settled.jsonl   (per-pick ledger, append-once per day)
  C:\\Reports\\PurpleSalmon\\pavlov-agent-scoreboard.md   (cumulative scoreboard)

Read-only. Run nightly (after highs settle) or on demand.
"""

import json
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import requests

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

REPORTS_ROOT = Path(r"C:\Reports\PurpleSalmon")
API = "https://api.elections.kalshi.com/trade-api/v2"
FEE_RATE = 0.10  # Pavlov-convention fee on winning margin
# Box < this = market disagrees with Pavlov. Forward record through 6/8: that
# cohort went 0/4 (market right every time) while box>=60 went 10/11.
MARKET_AGREE_MIN_BOX_C = 60

CITY_SERIES = {
    "Atlanta": "KXHIGHTATL", "Austin": "KXHIGHAUS", "Boston": "KXHIGHTBOS",
    "Chicago": "KXHIGHCHI", "DC": "KXHIGHTDC", "Dallas": "KXHIGHTDAL",
    "Denver": "KXHIGHDEN", "Houston": "KXHIGHTHOU", "LA": "KXHIGHLAX",
    "Las Vegas": "KXHIGHTLV", "Miami": "KXHIGHMIA", "Minneapolis": "KXHIGHTMIN",
    "NYC": "KXHIGHNY", "New Orleans": "KXHIGHTNOLA", "OKC": "KXHIGHTOKC",
    "Philadelphia": "KXHIGHPHIL", "Phoenix": "KXHIGHTPHX",
    "San Antonio": "KXHIGHTSATX", "San Francisco": "KXHIGHTSFO",
    "Seattle": "KXHIGHTSEA",
}
_MONTHS = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN",
           "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]

_session = requests.Session()
_session.headers["Accept"] = "application/json"


def event_code(d: date) -> str:
    return f"{d.strftime('%y')}{_MONTHS[d.month - 1]}{d.day:02d}"


def winning_bucket(series: str, d: date):
    """Return (floor_strike, cap_strike) of the YES bucket for series on date d."""
    code = event_code(d)
    min_close = int(time.mktime(d.timetuple()))
    cursor = None
    for _ in range(6):
        params = {"series_ticker": series, "status": "settled",
                  "min_close_ts": min_close, "limit": 1000}
        if cursor:
            params["cursor"] = cursor
        try:
            r = _session.get(f"{API}/markets", params=params, timeout=25)
            if r.status_code != 200:
                return None
            data = r.json()
        except Exception:
            return None
        for m in data.get("markets", []):
            ev = m.get("event_ticker") or ""
            if code in ev and m.get("result") == "yes":
                return (m.get("floor_strike"), m.get("cap_strike"))
        cursor = data.get("cursor")
        if not cursor:
            break
        time.sleep(0.1)
    return None


def leg_hits(leg: dict, yes_floor, yes_cap) -> bool:
    """True if a Pavlov leg corresponds to the settled YES bucket (midpoint match)."""
    if yes_floor is None and yes_cap is None:
        return False
    if leg.get("floor_f") is None or leg.get("ceiling_f") is None:
        return False  # open-ended leg — can't midpoint-match a closed YES bucket
    leg_mid = (leg["floor_f"] + leg["ceiling_f"]) / 2.0
    lo = yes_floor if yes_floor is not None else (yes_cap - 2)
    hi = yes_cap if yes_cap is not None else (yes_floor + 2)
    yes_mid = (lo + hi) / 2.0
    return abs(leg_mid - yes_mid) <= 1.0


def first_snapshot_takes(day_dir: Path):
    p = day_dir / "pavlov-agent.jsonl"
    if not p.exists():
        return None
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            snap = json.loads(line)
        except Exception:
            continue
        if snap.get("takes"):
            return snap  # earliest snapshot of the day with picks
    return None


def already_settled(ledger: Path) -> set[str]:
    done = set()
    if ledger.exists():
        for line in ledger.read_text(encoding="utf-8").splitlines():
            try:
                done.add(json.loads(line)["date"])
            except Exception:
                pass
    return done


def main() -> int:
    ledger = REPORTS_ROOT / "pavlov-agent-settled.jsonl"
    scoreboard = REPORTS_ROOT / "pavlov-agent-scoreboard.md"
    today = date.today()
    done = already_settled(ledger)

    day_dirs = sorted(
        p for p in REPORTS_ROOT.glob("2026-*") if p.is_dir() and (p / "pavlov-agent.jsonl").exists()
    )
    new_rows = []
    for dd in day_dirs:
        try:
            d = datetime.strptime(dd.name, "%Y-%m-%d").date()
        except ValueError:
            continue
        if d >= today or dd.name in done:
            continue
        snap = first_snapshot_takes(dd)
        if not snap:
            continue
        for t in snap["takes"]:
            series = CITY_SERIES.get(t["city"])
            if not series:
                continue
            yb = winning_bucket(series, d)
            if yb is None:
                print(f"[skip] {dd.name} {t['city']}: no settled YES bucket found")
                continue
            won = any(leg_hits(leg, yb[0], yb[1]) for leg in t["legs"])
            # Prefer the independently-captured REAL fillable ask over Pavlov's
            # stated (optimistically low) box cost.
            real = t.get("real_box_ask_cents")
            box_cost = real if real else t.get("box_cost_cents")
            price_src = "real_ask" if real else "stated"
            if box_cost is None:
                box_cost = sum(l.get("entry_cents", 0) for l in t["legs"]) or None
            gross = (100 - box_cost) if won else (-box_cost if box_cost else None)
            net = None
            if gross is not None:
                net = round((100 - box_cost) * (1 - FEE_RATE) - 0) if won else gross
            new_rows.append({
                "date": dd.name,
                "city": t["city"],
                "legs": [f"{l['floor_f']}-{l['ceiling_f']}" for l in t["legs"]],
                "box_cost_cents": box_cost,
                "confidence_pct": t.get("confidence_pct"),
                "anchor": t.get("anchor"),
                "yes_bucket": yb,
                "won": won,
                "gross_cents": gross,
                "net_cents": net,
                "box_volume": t.get("box_volume"),
                "price_src": price_src,
                "captured_at": snap.get("ts"),
            })

    if new_rows:
        with ledger.open("a", encoding="utf-8") as f:
            for r in new_rows:
                f.write(json.dumps(r) + "\n")
        print(f"[ok] settled {len(new_rows)} new picks -> {ledger}")
    else:
        print("[ok] no new days to settle")

    # Rebuild scoreboard from full ledger.
    rows = []
    if ledger.exists():
        for line in ledger.read_text(encoding="utf-8").splitlines():
            try:
                rows.append(json.loads(line))
            except Exception:
                pass
    write_scoreboard(scoreboard, rows)
    print(f"[ok] scoreboard -> {scoreboard}")
    return 0


def _capture_hour(row: dict) -> int | None:
    ts = row.get("captured_at")
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts).hour
    except ValueError:
        return None


def cohort_line(label: str, rows: list[dict]) -> str:
    n = len(rows)
    if not n:
        return f"- {label}: no settled picks yet"
    wins = sum(1 for r in rows if r["won"])
    net = sum(r["net_cents"] for r in rows if r.get("net_cents") is not None)
    return (
        f"- {label}: **{n}**  ·  win {round(100 * wins / n)}%  "
        f"·  net EV **{net / n:+.1f}¢/box**  ·  net total {net / 100:+.2f}"
    )


def write_scoreboard(path: Path, rows: list[dict]) -> None:
    scored = [r for r in rows if r.get("gross_cents") is not None]
    n = len(scored)
    wins = sum(1 for r in scored if r["won"])
    gross = sum(r["gross_cents"] for r in scored)
    net = sum(r["net_cents"] for r in scored if r.get("net_cents") is not None)
    win_pct = round(100 * wins / n) if n else 0
    gross_ev = round(gross / n, 1) if n else 0
    net_ev = round(net / n, 1) if n else 0

    priced = [r for r in scored if r.get("box_cost_cents") is not None]
    agree = [r for r in priced if r["box_cost_cents"] >= MARKET_AGREE_MIN_BOX_C]
    disagree = [r for r in priced if r["box_cost_cents"] < MARKET_AGREE_MIN_BOX_C]

    early = [r for r in scored if _capture_hour(r) is not None and _capture_hour(r) < 12]
    late = [r for r in scored if _capture_hour(r) is not None and _capture_hour(r) >= 12]

    lines = [
        "# Pavlov Agent — Forward Scoreboard",
        "",
        f"Generated: {datetime.now().isoformat(timespec='seconds')}",
        "",
        "**$0 forward test of the Pavlov AGENT-tab `Scan Live Weather` picks.** "
        "Each day's first TAKE snapshot, settled vs Kalshi public settlement "
        "(independent ground truth). A box wins if the settled high lands in "
        "either leg. Gross = win:(100−box_cost) / lose:(−box_cost). Net applies "
        "~10% fee on winning margin.",
        "",
        f"- Settled picks: **{n}**  ·  Win rate: **{win_pct}%**  "
        f"·  Gross EV: **{gross_ev:+}¢/box**  ·  Net EV: **{net_ev:+}¢/box**  "
        f"·  Net total: **{net/100:+.2f}** (per 1 contract/box)",
        "",
        f"## Market-disagreement filter (cutoff: box ≥ {MARKET_AGREE_MIN_BOX_C}¢)",
        "",
        "Pavlov's confidence is flat 92–98% regardless of outcome; the box price "
        "is the market's probability. FILTERED = the tradable policy (skip picks "
        "the market prices cheap).",
        "",
        cohort_line(f"FILTERED (box ≥ {MARKET_AGREE_MIN_BOX_C}¢, market agrees)", agree),
        cohort_line(f"dropped (box < {MARKET_AGREE_MIN_BOX_C}¢, market disagrees)", disagree),
        "",
        "## Publish-time split (his picks appear anywhere from midnight to 5 PM)",
        "",
        cohort_line("published before noon PT", early),
        cohort_line("published noon or later (part of day's high already known)", late),
        "",
        "| Date | City | Legs | Box¢ | Src | Pub | Conf | YES bucket | Win | Gross¢ | Net¢ |",
        "|------|------|------|------|-----|-----|------|-----------|-----|--------|------|",
    ]
    for r in sorted(rows, key=lambda x: (x["date"], x["city"])):
        yb = r.get("yes_bucket") or ["?", "?"]
        pub = (r.get("captured_at") or "")[11:16] or "?"
        src = "real" if r.get("price_src") == "real_ask" else "stated"
        lines.append(
            f"| {r['date']} | {r['city']} | {'+'.join(r['legs'])} | "
            f"{r.get('box_cost_cents','?')} | {src} | {pub} | "
            f"{r.get('confidence_pct','?')}% | "
            f"{yb[0]}–{yb[1]} | {'✅' if r['won'] else '❌'} | "
            f"{r.get('gross_cents','?'):+} | {r.get('net_cents','?')} |"
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
