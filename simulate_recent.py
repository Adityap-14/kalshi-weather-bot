"""
simulate_recent.py

Replays the matrix against the last N days where we have both a plan AND its
outcome (plan in issue #N, outcomes in #N+1's postmortem). For each city:

  - shows the matrix's decision based on PDF V7 + tier (no live drift, since
    we don't have intraday historical NWS/OM data)
  - shows the PDF's stated entry/exit triggers (time windows)
  - shows the actual outcome (HIT/MISS, actual high, P/L)
  - shows what the simulated $100 account would have done

Output: C:\\Reports\\PurpleSalmon\\simulation-recent.md
"""

import json
import os
import re
import sys
from datetime import date
from pathlib import Path

from anthropic import Anthropic

from decision_matrix import LiveSignals, score_position, explain_breakdown

REPORTS_ROOT = Path(r"C:\Reports\PurpleSalmon")
OUT_PATH = REPORTS_ROOT / "simulation-recent.md"
MODEL = "claude-sonnet-4-6"
DAYS_BACK = 2
ACCOUNT_CAPITAL = 100.0


EXTRACTION_SYSTEM = """You extract structured trading data from Purple Salmon
summaries. For the requested issues, return a JSON object that the simulator
can pass to the deterministic decision matrix and outcome matcher.

For each issue's PLAN, list every position the publisher approved with:
  city, pdf_v7_confidence (number), margin_tier (GOOD|ACCEPTABLE|FRAGILE|EXCELLENT),
  box_floor_f, box_ceiling_f, size_pct_of_book, entry_trigger (string with
  station + time + threshold), exit_trigger (string with time + condition).

For each issue's OUTCOMES section (covering the PREVIOUS day's positions),
list every result with:
  city, result (HIT|MISS|MISS_OVER|MISS_UNDER|BLOCKED), actual_high_f,
  pl_dollars (Maxwell's reported P/L on his hypothetical $10k book).

If a field is missing in the source text, set it to null. Do not invent values."""


def load_recent_summaries(n: int) -> list[tuple[int, str, str]]:
    """Return last n+1 (issue_number, folder_name, summary_text) sorted by date,
    so we can pair issue[i].plan with issue[i+1].outcomes."""
    folders = sorted(
        p for p in REPORTS_ROOT.iterdir()
        if p.is_dir() and re.match(r"\d{4}-\d{2}-\d{2}$", p.name)
    )
    out = []
    for f in folders[-(n + 1):]:
        s = f / "summary.md"
        if not s.exists():
            continue
        text = s.read_text(encoding="utf-8")
        m = re.search(r"#\s*(\d+)", text[:200])
        if not m:
            continue
        out.append((int(m.group(1)), f.name, text))
    return sorted(out)


def main() -> int:
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        print("[error] ANTHROPIC_API_KEY not set.")
        return 2

    recent = load_recent_summaries(DAYS_BACK)
    if len(recent) < 2:
        print(f"[error] Need at least 2 summaries; have {len(recent)}")
        return 3

    issues_block = "\n\n".join(f"## ISSUE #{n} ({d})\n{t}" for n, d, t in recent)
    extract_tool = {
        "name": "submit_extracts",
        "description": "Submit per-issue plans and outcomes for simulation.",
        "input_schema": {
            "type": "object",
            "properties": {
                "issues": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "issue_number": {"type": "integer"},
                            "date": {"type": "string"},
                            "plan": {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "city": {"type": "string"},
                                        "pdf_v7_confidence": {"type": ["number", "null"]},
                                        "margin_tier": {"type": ["string", "null"]},
                                        "box_floor_f": {"type": ["number", "null"]},
                                        "box_ceiling_f": {"type": ["number", "null"]},
                                        "size_pct_of_book": {"type": ["number", "null"]},
                                        "entry_trigger": {"type": ["string", "null"]},
                                        "exit_trigger": {"type": ["string", "null"]},
                                    },
                                    "required": ["city"],
                                },
                            },
                            "outcomes_prior_day": {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "city": {"type": "string"},
                                        "result": {"type": "string"},
                                        "actual_high_f": {"type": ["number", "null"]},
                                        "pl_dollars": {"type": ["number", "null"]},
                                    },
                                    "required": ["city", "result"],
                                },
                            },
                        },
                        "required": ["issue_number", "plan", "outcomes_prior_day"],
                    },
                },
            },
            "required": ["issues"],
        },
    }

    client = Anthropic(api_key=api_key)
    print(f"[run] extracting structured data from {len(recent)} issues...")
    resp = client.messages.create(
        model=MODEL,
        max_tokens=6000,
        system=EXTRACTION_SYSTEM,
        messages=[{"role": "user", "content": issues_block + "\n\nCall submit_extracts."}],
        tools=[extract_tool],
        tool_choice={"type": "tool", "name": "submit_extracts"},
    )
    extraction = None
    for block in resp.content:
        if getattr(block, "type", "") == "tool_use" and block.name == "submit_extracts":
            extraction = block.input
            break
    if not extraction:
        print("[error] no extraction returned")
        return 4

    issues = extraction["issues"]
    # Pair plan[i] with outcomes inside issue[i+1]
    pairs: list[tuple[dict, dict | None]] = []
    by_num = {it["issue_number"]: it for it in issues}
    for it in issues:
        next_it = by_num.get(it["issue_number"] + 1)
        # If exact next not present, take the first issue > current with non-empty outcomes
        if not next_it:
            higher = sorted(
                (i for i in issues if i["issue_number"] > it["issue_number"]),
                key=lambda x: x["issue_number"],
            )
            for h in higher:
                if h.get("outcomes_prior_day"):
                    next_it = h
                    break
        pairs.append((it, next_it))

    md: list[str] = [
        f"# Simulation — last {DAYS_BACK} matched issues",
        "",
        f"_Matrix run against past PDFs. No intraday drift signals (we don't have "
        f"historical hourly NWS/OM for past days), so this isolates how the "
        f"V7 thresholds + tier rules would have allocated alone._",
        "",
    ]

    total_matrix_pl = 0.0
    total_maxwell_pl = 0.0
    total_correct_calls = 0
    total_calls = 0

    for plan_issue, outcome_issue in pairs:
        if not outcome_issue:
            md += [
                f"## Issue #{plan_issue['issue_number']} ({plan_issue.get('date','?')}) — plan",
                "",
                "_Next issue's postmortem not available yet — outcomes pending._",
                "",
            ]
            continue
        outcomes_by_city = {
            o["city"].strip().upper(): o
            for o in outcome_issue.get("outcomes_prior_day") or []
        }

        md += [
            f"## Issue #{plan_issue['issue_number']} ({plan_issue.get('date','?')})  ·  outcomes from #{outcome_issue['issue_number']}",
            "",
            "| City | Matrix | Score vs threshold | Actual | Result | Maxwell P/L $10k | Sim P/L $100 |",
            "|------|--------|--------------------|--------|--------|-----------------:|------------:|",
        ]

        issue_matrix_pl = 0.0
        issue_maxwell_pl = 0.0
        for pos in plan_issue.get("plan") or []:
            city = pos["city"]
            tier = pos.get("margin_tier") or "ACCEPTABLE"
            # Normalize EXCELLENT → treat as GOOD threshold (it's actually a sub-tier per V7)
            normalized_tier = "GOOD" if tier == "EXCELLENT" else tier
            v7 = pos.get("pdf_v7_confidence")
            if v7 is None or pos.get("box_floor_f") is None or pos.get("box_ceiling_f") is None:
                md.append(f"| {city} | (insufficient data) | — | — | — | — | — |")
                continue
            signals = LiveSignals(
                pdf_status="APPROVED",
                box_floor_f=pos["box_floor_f"],
                box_ceiling_f=pos["box_ceiling_f"],
            )
            decision = score_position(city, v7, normalized_tier, signals)

            outcome = outcomes_by_city.get(city.strip().upper())
            actual = outcome.get("actual_high_f") if outcome else None
            result = outcome.get("result") if outcome else "PENDING"
            maxwell_pl = outcome.get("pl_dollars") if outcome else None

            # Simulated P/L on our $100 book: scale Maxwell's by 1/100 (his is $10k)
            sim_pl = None
            if decision.action == "ENTER" and maxwell_pl is not None:
                sim_pl = round(maxwell_pl / 100.0, 2)
                issue_matrix_pl += sim_pl
            elif decision.action == "ENTER":
                sim_pl = 0.0

            if maxwell_pl is not None:
                issue_maxwell_pl += maxwell_pl

            if outcome and decision.action == "ENTER":
                total_calls += 1
                if result == "HIT":
                    total_correct_calls += 1
            elif outcome and decision.action in ("SKIP", "HARD_BLOCK"):
                total_calls += 1
                if result in ("MISS", "MISS_OVER", "MISS_UNDER"):
                    total_correct_calls += 1

            md.append(
                f"| {city} | **{decision.action}** | "
                f"{decision.score:.0f} vs {decision.threshold} ({normalized_tier}) | "
                f"{actual if actual is not None else '—'}°F | {result} | "
                f"{'$'+format(maxwell_pl,'+.0f') if maxwell_pl is not None else '—'} | "
                f"{'$'+format(sim_pl,'+.2f') if sim_pl is not None else '—'} |"
            )

        md += [
            "",
            f"**Issue totals** — sim P/L on $100 book: **${issue_matrix_pl:+.2f}**  ·  "
            f"Maxwell P/L on $10k book: **${issue_maxwell_pl:+.0f}**",
            "",
        ]

        # Add a per-city timeline note
        md += ["**Entry / exit triggers per position:**", ""]
        for pos in plan_issue.get("plan") or []:
            md.append(
                f"- **{pos['city']}** — "
                f"entry: {pos.get('entry_trigger') or '—'}  ·  "
                f"exit: {pos.get('exit_trigger') or '—'}"
            )
        md += ["", "---", ""]

        total_matrix_pl += issue_matrix_pl
        total_maxwell_pl += issue_maxwell_pl

    md += [
        "## Aggregate",
        "",
        f"- Matched issues simulated: {sum(1 for _, o in pairs if o)}",
        f"- Calls with known outcome: {total_calls}",
        f"- Correct calls (matrix decision matched outcome): {total_correct_calls} "
        f"({(total_correct_calls/total_calls*100) if total_calls else 0:.0f}%)",
        f"- Simulated $100 P/L: **${total_matrix_pl:+.2f}**",
        f"- Maxwell hypothetical $10k P/L: **${total_maxwell_pl:+.0f}**",
        "",
        "_Note: P/L is scaled directly (Maxwell × 1/100). Real Kalshi execution "
        "would add bid/ask spread and rounding to integer contract counts, so real "
        "P/L would be slightly worse than this idealized simulation._",
        "",
    ]

    OUT_PATH.write_text("\n".join(md), encoding="utf-8")
    print(f"[ok] {OUT_PATH}")
    print(f"[tokens] in={resp.usage.input_tokens} out={resp.usage.output_tokens}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
