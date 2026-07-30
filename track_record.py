"""
track_record.py

Rolling empirical hit-rate computation from real Kalshi settlements.

Walks every dated folder in C:\\Reports\\PurpleSalmon, pairs each day's
decisions.json (what Maxwell published — box_floor_f, box_ceiling_f, V7,
margin_tier) with that same day's maxwell-audit.json (actual settled
nws_peak_f for the station). A "hit" = Maxwell's box contained the peak.

Aggregates per-city, per-V7-bucket, per-margin-tier with:
  - Wilson lower bound at 80% confidence (penalizes small samples)
  - Time decay: last 7 days weight 2.0, older days weight 1.0
  - Minimum sample floor: per-city stats only computed if N >= 5

Outputs:
  C:\\Reports\\PurpleSalmon\\track_record.json   (machine-readable)
  stdout: human-readable summary

MEASUREMENT ONLY — no code currently reads this to gate trades. Run nightly,
inspect drift over weeks. Gate when the table stabilizes (city tier stable
for 21+ days).
"""

from __future__ import annotations

import json
import math
import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

REPORTS_ROOT = Path(r"C:\Reports\PurpleSalmon")
OUTPUT_PATH = REPORTS_ROOT / "track_record.json"

WILSON_Z = 1.2816               # 80% one-sided confidence
RECENT_WINDOW_DAYS = 7
RECENT_WEIGHT = 2.0
OLDER_WEIGHT = 1.0
MIN_SAMPLES_PER_CITY = 5
PEAK_TOLERANCE_F = 0.0          # set >0 to be lenient on boundary cases
LOOKBACK_DAYS = 60


@dataclass(frozen=True)
class Outcome:
    issue_date: date
    city: str
    v7: float | None
    margin_tier: str | None
    box_floor_f: float | None
    box_ceiling_f: float | None
    actual_peak_f: float | None
    hit: bool | None             # None = unknown (missing audit data)


def wilson_lower_bound(hits: float, n: float, z: float = WILSON_Z) -> float:
    """Wilson score interval lower bound — penalizes low N.
    Accepts fractional hits/n because of time-decay weighting."""
    if n <= 0:
        return 0.0
    p = hits / n
    denom = 1.0 + z * z / n
    centre = p + z * z / (2.0 * n)
    margin = z * math.sqrt(max(0.0, p * (1.0 - p) / n + z * z / (4.0 * n * n)))
    return max(0.0, (centre - margin) / denom)


def time_weight(d: date, today: date) -> float:
    age = (today - d).days
    return RECENT_WEIGHT if age <= RECENT_WINDOW_DAYS else OLDER_WEIGHT


def parse_date_dir(p: Path) -> date | None:
    try:
        return datetime.strptime(p.name, "%Y-%m-%d").date()
    except ValueError:
        return None


def load_outcomes(today: date) -> list[Outcome]:
    cutoff = today - timedelta(days=LOOKBACK_DAYS)
    out: list[Outcome] = []
    for d in sorted(REPORTS_ROOT.iterdir()):
        if not d.is_dir():
            continue
        dt = parse_date_dir(d)
        if dt is None or dt < cutoff or dt > today:
            continue

        decisions_path = d / "decisions.json"
        audit_path = d / "maxwell-audit.json"
        if not decisions_path.exists():
            continue

        try:
            decisions = json.loads(decisions_path.read_text(encoding="utf-8"))
        except Exception as e:
            print(f"[skip] {dt} decisions.json unreadable: {e}", file=sys.stderr)
            continue

        audit_cities: dict = {}
        if audit_path.exists():
            try:
                audit_cities = json.loads(audit_path.read_text(encoding="utf-8")).get("cities", {})
            except Exception:
                pass

        for pos in decisions.get("positions") or []:
            city = pos.get("city")
            if not city:
                continue
            box_floor = pos.get("box_floor_f")
            box_ceiling = pos.get("box_ceiling_f")
            actual_peak: float | None = None
            audit_entry = audit_cities.get(city) or {}
            ap = audit_entry.get("nws_peak_f")
            if ap is not None:
                try:
                    actual_peak = float(ap)
                except (TypeError, ValueError):
                    actual_peak = None
            # Fallback: NWS API only returns recent days. For older days use the
            # winning leg's midpoint as the peak proxy — settlement is the
            # actual ground truth Kalshi paid out on.
            if actual_peak is None:
                winning = (audit_entry.get("winning_legs") or [])
                if winning:
                    try:
                        f0 = float(winning[0].get("floor_f"))
                        c0 = float(winning[0].get("cap_f"))
                        actual_peak = (f0 + c0) / 2.0
                    except (TypeError, ValueError):
                        actual_peak = None

            hit: bool | None
            if actual_peak is None or box_floor is None or box_ceiling is None:
                hit = None
            else:
                hit = (
                    float(box_floor) - PEAK_TOLERANCE_F
                    <= actual_peak
                    <= float(box_ceiling) + PEAK_TOLERANCE_F
                )

            out.append(Outcome(
                issue_date=dt,
                city=city,
                v7=pos.get("pdf_v7_confidence"),
                margin_tier=pos.get("margin_tier"),
                box_floor_f=box_floor,
                box_ceiling_f=box_ceiling,
                actual_peak_f=actual_peak,
                hit=hit,
            ))
    return out


def v7_bucket(v7: float | None) -> str:
    if v7 is None:
        return "unknown"
    if v7 >= 98: return "98+"
    if v7 >= 95: return "95-97"
    if v7 >= 92: return "92-94"
    if v7 >= 88: return "88-91"
    return "<88"


def aggregate(outcomes: list[Outcome], today: date) -> dict:
    """Return {by_city, by_v7, by_margin_tier} each with weighted hit / n / wilson_lb."""
    def empty() -> dict:
        return {"hits": 0.0, "n": 0.0, "raw_hits": 0, "raw_n": 0, "days": set()}

    by_city: dict[str, dict] = {}
    by_v7: dict[str, dict] = {}
    by_tier: dict[str, dict] = {}

    for o in outcomes:
        if o.hit is None:
            continue
        w = time_weight(o.issue_date, today)
        hit_val = 1.0 if o.hit else 0.0

        for bucket, key in (
            (by_city, o.city),
            (by_v7, v7_bucket(o.v7)),
            (by_tier, o.margin_tier or "unknown"),
        ):
            entry = bucket.setdefault(key, empty())
            entry["hits"] += hit_val * w
            entry["n"] += w
            entry["raw_hits"] += int(o.hit)
            entry["raw_n"] += 1
            entry["days"].add(o.issue_date.isoformat())

    def finalize(d: dict, min_n: int = 0) -> dict:
        out = {}
        for k, e in d.items():
            if e["raw_n"] < min_n:
                continue
            point = e["raw_hits"] / e["raw_n"] if e["raw_n"] else 0.0
            decayed = e["hits"] / e["n"] if e["n"] else 0.0
            lb = wilson_lower_bound(e["hits"], e["n"])
            out[k] = {
                "samples": e["raw_n"],
                "hits": e["raw_hits"],
                "point_estimate": round(point, 3),
                "decayed_estimate": round(decayed, 3),
                "wilson_lb_80": round(lb, 3),
                "distinct_days": len(e["days"]),
            }
        return dict(sorted(out.items(), key=lambda kv: -kv[1]["wilson_lb_80"]))

    return {
        "by_city": finalize(by_city, MIN_SAMPLES_PER_CITY),
        "by_city_thin": finalize(by_city, 1),   # everything, including N<5
        "by_v7_bucket": finalize(by_v7, 1),
        "by_margin_tier": finalize(by_tier, 1),
    }


def render_summary(agg: dict, n_outcomes: int, n_with_audit: int) -> str:
    lines: list[str] = []
    lines.append(f"track_record — {n_with_audit}/{n_outcomes} positions have audit data\n")

    def section(title: str, table: dict, key_fmt: str = "12") -> None:
        lines.append(f"== {title} ==")
        lines.append(f"  {'key':<{key_fmt}}  hits/N    point    decayed   wilson_lb80")
        for k, v in table.items():
            lines.append(
                f"  {k:<{key_fmt}}  {v['hits']:>3}/{v['samples']:<3}  "
                f"{v['point_estimate']:>6.1%}   {v['decayed_estimate']:>6.1%}   "
                f"{v['wilson_lb_80']:>6.1%}"
            )
        lines.append("")

    if agg["by_city"]:
        section(f"by city (N >= {MIN_SAMPLES_PER_CITY}, sorted by wilson_lb)", agg["by_city"], key_fmt="14")
    else:
        lines.append(f"by city: no city has >= {MIN_SAMPLES_PER_CITY} samples yet\n")

    section("by city (all, INCLUDING thin samples — do not gate on these)",
            agg["by_city_thin"], key_fmt="14")
    section("by V7 bucket", agg["by_v7_bucket"], key_fmt="8")
    section("by margin tier", agg["by_margin_tier"], key_fmt="12")

    lines.append("Reminder: this file is MEASUREMENT ONLY. No trades are gated on it.")
    lines.append(f"Min samples for city-level inclusion: {MIN_SAMPLES_PER_CITY}.")
    lines.append(f"Wilson LB at 80% confidence. Recent {RECENT_WINDOW_DAYS}d weighted {RECENT_WEIGHT}x.")
    return "\n".join(lines)


def main() -> int:
    today = date.today()
    outcomes = load_outcomes(today)
    n_with_audit = sum(1 for o in outcomes if o.hit is not None)
    agg = aggregate(outcomes, today)

    payload = {
        "computed_at": datetime.now().isoformat(timespec="seconds"),
        "today": today.isoformat(),
        "lookback_days": LOOKBACK_DAYS,
        "min_samples_per_city": MIN_SAMPLES_PER_CITY,
        "wilson_z_80_pct": WILSON_Z,
        "recent_window_days": RECENT_WINDOW_DAYS,
        "recent_weight": RECENT_WEIGHT,
        "n_outcomes_total": len(outcomes),
        "n_outcomes_with_audit": n_with_audit,
        "aggregates": agg,
        "note": "MEASUREMENT ONLY — no trade gating reads this file. "
                "Wait for table to stabilize over 21+ days before using.",
    }

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    print(render_summary(agg, len(outcomes), n_with_audit))
    print(f"\nwrote {OUTPUT_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
