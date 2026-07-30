"""
summarize_pdf.py

Reads a Purple Salmon Report PDF and writes a ~500-token summary.md next to it.
Run on a single date folder, or with --all to backfill every PDF in the archive.

Usage:
    python summarize_pdf.py                   # today's date folder
    python summarize_pdf.py 2026-05-14        # one specific day
    python summarize_pdf.py --all             # all date folders missing summary.md

Env: ANTHROPIC_API_KEY must be set.
"""

import os
import sys
from datetime import date
from pathlib import Path

from pypdf import PdfReader

from llm_client import call_tool, LLMError

REPORTS_ROOT = Path(r"C:\Reports\PurpleSalmon")

SYSTEM_PROMPT = """You summarize daily Purple Salmon Reports for an autonomous
weather-market trading agent. Your summary is the only thing the agent will see
about this day — be precise, structured, and dense.

CRITICAL: Each Maxwell PDF starts with a "POST-MORTEM" or "RESULT" section that
contains a TABLE with the PREVIOUS day's outcomes (columns like: Position, Box,
Actual, Result, Alloc, P/L, Key). The "Result" column is the source of truth:
HIT or MISS for every position that day. This is the most valuable data in the
PDF. Extract every row of this table.

Output MUST follow this exact markdown template:

# Issue #{N} · {YYYY-MM-DD} · {STATUS: PLAN-ONLY | FINALIZED}

## Protocol
{V-version if mentioned, key new rules or amendments}

## Plan (positions taken this day)
{One bullet per position: City · Box · Sizing% · V7% · Margin · Strategy/Anchor · Flags}

## Blocked / Auto-pass
{One bullet per skipped city: City · Reason · Confidence drop if applicable}

## Active V7 rules referenced today
{Bullets like "NNW gusts ≥30 → 2% cap" etc.}

## Outcomes for PRIOR day (from THIS issue's postmortem)
{Table or bullets — one entry per prior-day position with HIT/MISS result + P/L.
Format: "City · Box X-Y · Actual Z · HIT/MISS · Alloc% · P/L $".
If the PDF has no postmortem section at all (rare — usually the first page has
one), write "no postmortem section found".}

## Lessons / new rules
{Any new rule or correction introduced this issue. Else "none".}

## Total deployed / expected
{e.g. "$1,800 / 18% · max profit $418 if all hit"}

Keep total length under 700 tokens. Use bullets/tables, not paragraphs. No prose padding."""


def read_pdf_text(pdf_path: Path) -> str:
    reader = PdfReader(str(pdf_path))
    parts = []
    for page in reader.pages:
        parts.append(page.extract_text() or "")
    return "\n".join(parts)


def summarize(pdf_path: Path) -> str:
    """Use the tool-call wrapper to get a structured markdown summary back."""
    text = read_pdf_text(pdf_path)
    tool_schema = {
        "description": "Submit the daily issue summary as markdown.",
        "input_schema": {
            "type": "object",
            "properties": {"summary_markdown": {"type": "string"}},
            "required": ["summary_markdown"],
        },
    }
    result = call_tool(
        system=SYSTEM_PROMPT,
        user_message=f"PDF contents:\n\n{text}\n\nCall submit_summary.",
        tool_name="submit_summary",
        tool_schema=tool_schema,
        max_tokens=2000,
    )
    return result["tool_input"].get("summary_markdown", "")


def find_pdf(folder: Path) -> Path | None:
    pdfs = list(folder.glob("*Issue*.pdf"))
    return pdfs[0] if pdfs else None


def process_folder(folder: Path, force: bool) -> bool:
    summary_path = folder / "summary.md"
    if summary_path.exists() and not force:
        print(f"[skip] {folder.name} (summary exists)")
        return False
    pdf_path = find_pdf(folder)
    if not pdf_path:
        print(f"[skip] {folder.name} (no PDF)")
        return False
    print(f"[run ] {folder.name} ({pdf_path.name})")
    try:
        summary = summarize(pdf_path)
    except LLMError as e:
        print(f"[fail] all LLM providers failed: {e}")
        return False
    summary_path.write_text(summary, encoding="utf-8")
    print(f"[ok  ] {summary_path}")
    return True


def main() -> int:
    args = sys.argv[1:]
    force = "--force" in args
    args = [a for a in args if a != "--force"]

    if not args:
        targets = [REPORTS_ROOT / date.today().isoformat()]
    elif args == ["--all"]:
        targets = sorted(p for p in REPORTS_ROOT.iterdir() if p.is_dir() and p.name[:4].isdigit())
    else:
        targets = [REPORTS_ROOT / a for a in args]

    summarized = 0
    for folder in targets:
        if folder.is_dir():
            if process_folder(folder, force):
                summarized += 1
    print(f"\n[final] summarized {summarized} folder(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
