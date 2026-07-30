"""Extract Maxwell's strategy rules from all PDFs.

Reads every PDF in PurpleSalmon/ folders, scans for protocol rules, named
patterns, sizing rules, and corrections. Compiles a master rulebook.

Output: C:\\Reports\\PurpleSalmon\\strategy-rulebook.md
"""
import re
from collections import defaultdict
from pathlib import Path

from pypdf import PdfReader

REPORTS = Path(r"C:\Reports\PurpleSalmon")

# Patterns to scan for
PROTOCOL_PATTERN = re.compile(r"Protocol\s+(V\d+)", re.IGNORECASE)
AMENDMENT_PATTERN = re.compile(r"\b(A\d+)\b\s+([^\.\n]{5,120})", re.IGNORECASE)
RULE_PATTERN = re.compile(r"\bRule\s+(\d+)\b\s*[:\-]?\s*([^\.\n]{5,150})", re.IGNORECASE)
NAMED_PATTERN = re.compile(
    r"\b(PFL|Post-Frontal Lift|PSW|Sea Breeze Cap|Desert Clock|Maritime Furnace|"
    r"850mb Proxy|Pre-Storm Window|Storm-Suppress|Post-Frontal Lock|"
    r"Box Floor[/]?Ceiling Check|Three-way alignment)\b",
    re.IGNORECASE)
TIER_THRESHOLD_PATTERN = re.compile(
    r"\b(EXCELLENT|GOOD|ACCEPTABLE|FRAGILE)\b\s*[^\n]{0,40}?(\d+)%",
    re.IGNORECASE)
SIZING_PATTERN = re.compile(r"\b(\d+)%\s*(?:cap|allocation|max|sizing|hard cap)", re.IGNORECASE)
KOKC_PATTERN = re.compile(r"KOKC\s*[\-−]\s*\d+%", re.IGNORECASE)
MOMENTUM_PATTERN = re.compile(
    r"MOMENTUM\s+SINGLE[:\s]+([^.\n]{20,300})", re.IGNORECASE)
TERMINAL_PATTERN = re.compile(
    r"TERMINAL\s+(?:PLAY|HEDGE)[:\s]+([^.\n]{20,300})", re.IGNORECASE)
ANCHOR_PATTERN = re.compile(r"(?:Session\s+)?[Aa]nchor[^.\n]{5,200}")
EXIT_TRIGGER_PATTERN = re.compile(
    r"EXIT\s+(?:PLAYBOOK|TRIGGER|RULE)[^\n]{5,200}", re.IGNORECASE)


def extract_pdf_text(p: Path) -> str:
    try:
        r = PdfReader(str(p))
        return "\n".join(page.extract_text() or "" for page in r.pages)
    except Exception as e:
        return ""


def main() -> None:
    pdfs = sorted(REPORTS.glob("*/[!.]*.pdf"))
    print(f"Scanning {len(pdfs)} PDFs...")

    protocols = defaultdict(int)  # V7 → count
    amendments = defaultdict(list)  # A4 → [snippets]
    rules = defaultdict(list)  # Rule 9 → [snippets]
    named_patterns = defaultdict(int)  # PFL → count
    tier_thresholds = defaultdict(list)  # GOOD → [92, 92, 92]
    momentum_examples = []
    terminal_examples = []
    anchor_examples = []
    kokc_correction_count = 0

    for pdf in pdfs:
        txt = extract_pdf_text(pdf)
        if not txt:
            continue

        # Protocols
        for m in PROTOCOL_PATTERN.finditer(txt):
            protocols[m.group(1).upper()] += 1

        # Amendments
        for m in AMENDMENT_PATTERN.finditer(txt):
            tag = m.group(1).upper()
            snippet = m.group(2).strip()
            if len(amendments[tag]) < 3:
                amendments[tag].append(snippet[:150])

        # Numbered rules
        for m in RULE_PATTERN.finditer(txt):
            num = m.group(1)
            snippet = m.group(2).strip()
            if len(rules[num]) < 3:
                rules[num].append(snippet[:150])

        # Named weather patterns
        for m in NAMED_PATTERN.finditer(txt):
            named_patterns[m.group(1).lower()] += 1

        # Tier thresholds
        for m in TIER_THRESHOLD_PATTERN.finditer(txt):
            tier = m.group(1).upper()
            thresh = int(m.group(2))
            if thresh >= 80 and thresh <= 100:  # sanity filter
                tier_thresholds[tier].append(thresh)

        # KOKC corrections
        kokc_correction_count += len(KOKC_PATTERN.findall(txt))

        # Momentum singles
        for m in MOMENTUM_PATTERN.finditer(txt):
            if len(momentum_examples) < 10:
                momentum_examples.append((pdf.parent.name, m.group(1).strip()[:200]))

        # Terminal plays
        for m in TERMINAL_PATTERN.finditer(txt):
            if len(terminal_examples) < 10:
                terminal_examples.append((pdf.parent.name, m.group(1).strip()[:200]))

        # Anchor mentions
        for m in ANCHOR_PATTERN.finditer(txt):
            if len(anchor_examples) < 5:
                anchor_examples.append((pdf.parent.name, m.group(0).strip()[:200]))

    # Write rulebook
    lines = ["# Maxwell Strategy Rulebook (extracted from all PDFs)", ""]
    lines.append(f"_Scanned {len(pdfs)} PDFs from {pdfs[0].parent.name} to {pdfs[-1].parent.name}_")
    lines.append("")

    lines.append("## Protocols seen")
    for p, n in sorted(protocols.items()):
        lines.append(f"- **{p}** — appears in {n} PDFs")
    lines.append("")

    lines.append("## Amendments / numbered rules (A-rules)")
    for tag, snips in sorted(amendments.items()):
        lines.append(f"- **{tag}**")
        for s in snips:
            lines.append(f"  - {s}")
    lines.append("")

    lines.append("## Numbered rules")
    for num, snips in sorted(rules.items(), key=lambda x: int(x[0])):
        lines.append(f"- **Rule {num}**")
        for s in snips:
            lines.append(f"  - {s}")
    lines.append("")

    lines.append("## Named weather patterns / setups")
    for name, n in sorted(named_patterns.items(), key=lambda x: -x[1]):
        lines.append(f"- **{name}** — {n} occurrences")
    lines.append("")

    lines.append("## Tier threshold validation")
    for tier, vals in sorted(tier_thresholds.items()):
        if vals:
            from statistics import mode
            try:
                m = mode(vals)
            except Exception:
                m = vals[0]
            lines.append(f"- **{tier}**: mode={m}% (n={len(vals)}, range {min(vals)}-{max(vals)})")
    lines.append("")

    lines.append(f"## KOKC -5% correction mentions: **{kokc_correction_count}** occurrences")
    lines.append("")

    lines.append("## Momentum single plays (sample)")
    for d, snip in momentum_examples[:5]:
        lines.append(f"- _{d}_ — {snip}")
    lines.append("")

    lines.append("## Terminal hedge plays (sample)")
    for d, snip in terminal_examples[:5]:
        lines.append(f"- _{d}_ — {snip}")
    lines.append("")

    lines.append("## Anchor mentions (sample)")
    for d, snip in anchor_examples[:3]:
        lines.append(f"- _{d}_ — {snip}")
    lines.append("")

    out_path = REPORTS / "strategy-rulebook.md"
    out_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"wrote {out_path}")


if __name__ == "__main__":
    main()
