"""
pavlov_agent_adapter.py

Bridges the NEW Pavlov source (the PAVLOV AGENT chat-tab V-protocol report,
captured by pavlov_agent_scraper.py into <today>/pavlov-agent.jsonl) into the
LEGACY shapes the live trading pipeline already understands:

  - pavlov-scan.json  → position_cards[] (consumed by pavlov_validator.py,
                        decision_agent.py's Pavlov compaction, and the
                        pipeline hash_inputs / inputs_stale gates).
  - agent-plan.txt    → a DETERMINISTIC plain-text rendering of today's picks
                        (consumed by decision_agent.py as the "plan" in place
                        of Maxwell's PDF). Built only from stable fields
                        (cities, legs, entry prices, confidence, anchor) — NOT
                        timestamps or live asks — so decision_agent's
                        content-hash extraction cache holds across ticks unless
                        the picks themselves change. Keeps LLM spend bounded.

Read-only w.r.t. trading. Does NOT scrape — it consumes whatever the dedicated
"Purple Salmon Pavlov Agent" scheduled task already captured. The pipeline
must not launch a second Playwright context against the shared profile.

Freshness: if the newest snapshot for today is older than AGENT_MAX_AGE_MIN,
the adapter refuses to refresh pavlov-scan.json (leaves any prior file stale /
absent) so the pipeline's freshness gate trips and skips trading on stale picks.

Exit codes: 0 ok (or nothing-fresh-to-do — non-fatal) · 0 always unless crash.
"""

import json
import sys
from datetime import date, datetime
from pathlib import Path

REPORTS_ROOT = Path(r"C:\Reports\PurpleSalmon")
# Max age of the newest agent snapshot before we treat picks as stale. The
# dedicated scraper task runs every 10 min (5 AM-6 PM PT), so 45 tolerates a
# few missed runs before the freshness gate blocks trading on stale picks.
AGENT_MAX_AGE_MIN = 45

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass


def today_dir() -> Path:
    d = REPORTS_ROOT / date.today().isoformat()
    d.mkdir(parents=True, exist_ok=True)
    return d


def load_snapshots(jsonl_path: Path) -> list[dict]:
    if not jsonl_path.exists():
        return []
    out = []
    for ln in jsonl_path.read_text(encoding="utf-8").splitlines():
        ln = ln.strip()
        if not ln:
            continue
        try:
            out.append(json.loads(ln))
        except json.JSONDecodeError:
            continue
    return out


def pick_snapshot(snapshots: list[dict]) -> dict | None:
    """Prefer the most recent snapshot that actually has TAKE picks; otherwise
    the most recent snapshot at all (catalog-only days are still valid input)."""
    if not snapshots:
        return None
    with_takes = [s for s in snapshots if s.get("takes")]
    return (with_takes or snapshots)[-1]


def _snapshot_age_min(snap: dict) -> float | None:
    ts = snap.get("ts")
    if not ts:
        return None
    try:
        return (datetime.now() - datetime.fromisoformat(ts)).total_seconds() / 60.0
    except ValueError:
        return None


def _leg_label(leg: dict) -> str:
    f, c = leg.get("floor_f"), leg.get("ceiling_f")
    if f is not None and c is not None:
        return f"{f}°-{c}°"
    if c is not None:
        return f"≤{c}°"
    if f is not None:
        return f"≥{f}°"
    return "?"


def take_to_card(take: dict, catalog_by_city: dict[str, dict]) -> dict:
    """Map an agent TAKE pick to a legacy position_card."""
    city = take.get("city")
    cat = catalog_by_city.get(city, {})
    # Real fillable box ask (from live enrichment) is the honest cost; fall back
    # to the agent's stated box cost when no live quote was captured.
    box_cost = take.get("real_box_ask_cents")
    if box_cost is None:
        box_cost = take.get("box_cost_cents")

    limit_orders = []
    for leg in take.get("legs", []):
        f, c = leg.get("floor_f"), leg.get("ceiling_f")
        if f is None or c is None:
            continue  # validator's limit-order check needs a closed bucket
        price_c = leg.get("entry_cents")
        if price_c is None and leg.get("live_ask_cents") is not None:
            price_c = leg.get("live_ask_cents")
        limit_orders.append({
            "side": "YES",
            "floor_f": f,
            "ceiling_f": c,
            "price_dollars": round(price_c / 100.0, 2) if price_c is not None else None,
            "max_dollars": None,
            "count": None,
            "ticker": leg.get("ticker"),
        })

    return {
        "city": city,
        "status": "RECOMMENDED",
        "strategy": "agent_take",
        "confidence_pct": take.get("confidence_pct"),
        "box_cost_cents": box_cost,
        "margin_cents": None,
        "actual_high_f": cat.get("actual_running_f"),
        "nws_div_f": None,
        "expected_profit_dollars": None,
        "nws_f": cat.get("nws_f"),
        "mkt_implied_f": None,
        "warnings": [],
        "limit_orders": limit_orders,
        "sources": [],
        "v4_engine": {},
        "anchor": take.get("anchor"),
    }


def catalog_to_card(row: dict) -> dict:
    """Catalog-only city (no TAKE) → a WATCHING card for context / validation."""
    return {
        "city": row.get("city"),
        "status": "WATCHING",
        "strategy": "agent_catalog",
        "confidence_pct": None,
        "box_cost_cents": None,
        "margin_cents": None,
        "actual_high_f": row.get("actual_running_f"),
        "nws_div_f": None,
        "expected_profit_dollars": None,
        "nws_f": row.get("nws_f"),
        "mkt_implied_f": None,
        "warnings": [],
        "limit_orders": [],
        "sources": [],
        "v4_engine": {},
    }


def build_scan_json(snap: dict) -> dict:
    catalog = snap.get("catalog") or []
    catalog_by_city = {r.get("city"): r for r in catalog if r.get("city")}
    takes = snap.get("takes") or []
    take_cities = {t.get("city") for t in takes}

    cards = [take_to_card(t, catalog_by_city) for t in takes]
    cards += [catalog_to_card(r) for r in catalog
              if r.get("city") and r.get("city") not in take_cities]

    return {
        "captured_at": snap.get("ts") or datetime.now().isoformat(timespec="seconds"),
        "source": "pavlov_agent",
        "protocol": snap.get("protocol"),
        "tiles": {"SIGNALS": f"{len(takes)} TAKE"},
        "market_overview_rows": [],
        "position_cards": cards,
    }


def build_plan_text(snap: dict) -> str:
    """Deterministic plan text (no timestamps / live asks) → stable hash."""
    takes = snap.get("takes") or []
    catalog = snap.get("catalog") or []
    lines = [
        f"PAVLOV AGENT PLAN — {date.today().isoformat()}",
        f"PROTOCOL: {snap.get('protocol') or '(unknown)'}",
        "",
        f"# APPROVED POSITIONS (TAKE) — {len(takes)} POSITIONS",
    ]
    if not takes:
        lines.append("(no TAKE positions today — agent reported catalog only)")
    for t in takes:
        legs = t.get("legs") or []
        box = " + ".join(_leg_label(l) for l in legs) or "?"
        conf = t.get("confidence_pct")
        lines.append(
            f"\nTAKE: {t.get('city')} — Box {box}"
            + (f" — confidence {conf}%" if conf is not None else "")
        )
        buys = []
        for l in legs:
            p = l.get("entry_cents")
            if p is None and l.get("live_ask_cents") is not None:
                p = l.get("live_ask_cents")
            buys.append(f"YES on {_leg_label(l)} at {p if p is not None else '?'}¢")
        if buys:
            lines.append("  Buy " + " + ".join(buys))
        cost = t.get("box_cost_cents")
        anchor = t.get("anchor")
        meta = []
        if cost is not None:
            meta.append(f"Cost: {cost}¢")
        if anchor:
            meta.append(f"Physical Anchor: {anchor}")
        if meta:
            lines.append("  " + " · ".join(meta))

    lines += ["", "# CATALOG / WATCH (not approved)"]
    take_cities = {t.get("city") for t in takes}
    for r in catalog:
        if r.get("city") in take_cities:
            continue
        lines.append(
            f"- {r.get('city')}: NWS {r.get('nws_f')}°F, "
            f"actual running {r.get('actual_running_f')}°F"
        )
    return "\n".join(lines) + "\n"


def main() -> int:
    d = today_dir()
    snapshots = load_snapshots(d / "pavlov-agent.jsonl")
    snap = pick_snapshot(snapshots)
    if snap is None:
        print("[skip] no pavlov-agent snapshot for today yet")
        return 0

    age = _snapshot_age_min(snap)
    if age is not None and age > AGENT_MAX_AGE_MIN:
        print(f"[stale] newest agent snapshot is {age:.0f}m old "
              f"(>{AGENT_MAX_AGE_MIN}m) — not refreshing pavlov-scan.json; "
              f"freshness gate will skip trading on stale picks")
        return 0

    scan = build_scan_json(snap)
    (d / "pavlov-scan.json").write_text(json.dumps(scan, indent=2), encoding="utf-8")
    (d / "agent-plan.txt").write_text(build_plan_text(snap), encoding="utf-8")

    n_take = len(snap.get("takes") or [])
    n_cat = len(snap.get("catalog") or [])
    print(f"[ok] adapted agent snapshot ts={snap.get('ts')} "
          f"({n_take} TAKE, {n_cat} catalog) → pavlov-scan.json + agent-plan.txt")
    return 0


if __name__ == "__main__":
    sys.exit(main())
