"""
backtest_matrix.py

Backtests the decision matrix against historical Purple Salmon issues.

For every pair (issue N, issue N+1) where both summaries exist, treats issue
N's "Plan" as the positions taken and issue N+1's "Outcomes" as the results.
Computes hit rate by V7 confidence bucket and margin tier so we can calibrate
the matrix's score thresholds before going live.

Output: C:\\Reports\\PurpleSalmon\\backtest-report.md
"""

import os
import re
import sys
from pathlib import Path

from anthropic import Anthropic

REPORTS_ROOT = Path(r"C:\Reports\PurpleSalmon")
OUT_PATH = REPORTS_ROOT / "backtest-report.md"
MODEL = "claude-sonnet-4-6"

SYSTEM_PROMPT = """You are calibrating a quantitative decision matrix for the
Purple Salmon Experiment by backtesting against historical issues. You receive
a series of summarized daily issues. Each issue has:
  - A "Plan" section listing positions taken that day with V7 confidence and
    margin tier (GOOD / ACCEPTABLE / FRAGILE).
  - An "Outcomes" section that reports the PREVIOUS day's results (since
    Maxwell publishes the postmortem of day N-1 inside issue N).

Your task:

1. Pair each issue's Plan with the next issue's Outcomes. (Plan in #N matches
   Outcomes inside #N+1.) Skip any plan whose next issue is not provided.

2. For every matched position, extract:
   - City
   - V7 confidence %
   - Margin tier (GOOD / ACCEPTABLE / FRAGILE)
   - Outcome: HIT or MISS (or BLOCKED / SKIPPED if no entry)

3. Compute a calibration table:
   - Hit rate by V7 confidence bucket: <85%, 85-89%, 90-94%, 95-100%
   - Hit rate by margin tier
   - Hit rate by (tier × confidence bucket)

4. Compare against Maxwell's published entry thresholds:
   - GOOD margin: enter at 92%+
   - ACCEPTABLE: 95%+
   - FRAGILE: 97%+
   For each tier, report the hit rate AT and ABOVE the threshold vs BELOW it.
   If the threshold cleanly separates hits from misses, it's well-calibrated.

5. Propose live-drift penalty weights for the matrix. The matrix is:
      score = PDF_V7_confidence + live_drift_adjustments
      action = ENTER if score >= tier_threshold,
               WATCH if within 5 pts,
               SKIP otherwise.
   Recommend penalty magnitudes for: NWS gap >2°F, OM gap >2°F, peak below
   floor, peak above ceiling, hourly next-6h max outside box, Pavlov REMOVED,
   Slack rescan alert. Base your recommendations on (a) the hit-rate data
   when available, (b) sensible defaults when data is too thin.

6. Note data limitations honestly — small N, missing days, etc.

Output a markdown report. Use compact tables. Keep prose short."""


def load_summaries() -> list[tuple[int, str]]:
    """Return [(issue_number, summary_text), ...] sorted by issue number."""
    out: list[tuple[int, str]] = []
    for folder in sorted(REPORTS_ROOT.iterdir()):
        if not folder.is_dir() or not re.match(r"\d{4}-\d{2}-\d{2}$", folder.name):
            continue
        s = folder / "summary.md"
        if not s.exists():
            continue
        text = s.read_text(encoding="utf-8")
        m = re.search(r"#\s*(\d+)", text[:200])
        if not m:
            continue
        out.append((int(m.group(1)), text))
    return sorted(out)


def main() -> int:
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        print("[error] ANTHROPIC_API_KEY not set.")
        return 2

    summaries = load_summaries()
    if len(summaries) < 2:
        print(f"[error] Need at least 2 summaries; have {len(summaries)}")
        return 3

    issues_block = "\n\n".join(
        f"## ISSUE #{n}\n{text}" for n, text in summaries
    )

    user_msg = (
        f"# Historical issues ({len(summaries)} total, issue numbers "
        f"{summaries[0][0]}..{summaries[-1][0]}):\n\n{issues_block}\n\n"
        f"Produce the backtest calibration report."
    )

    client = Anthropic(api_key=api_key)
    print(f"[run] {len(summaries)} summaries, calling Claude...")
    resp = client.messages.create(
        model=MODEL,
        max_tokens=4000,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": user_msg}],
    )
    report = "".join(b.text for b in resp.content if hasattr(b, "text"))
    OUT_PATH.write_text(report, encoding="utf-8")
    print(f"[ok] {OUT_PATH}")
    print(f"[tokens] in={resp.usage.input_tokens} out={resp.usage.output_tokens}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
