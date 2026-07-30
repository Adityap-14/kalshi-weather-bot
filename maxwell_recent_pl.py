"""Extract Maxwell's published daily P/L from recent postmortems."""
import re
import sys
from pathlib import Path
from pypdf import PdfReader

ROOT = Path(r"C:\Reports\PurpleSalmon")
days = [
    ("5/13 #135 plan → 9/10",  ROOT / "2026-05-13/2026-05-13_Purple Salmon Report Issue #135.pdf"),
    ("5/14 #136 plan → 8/8",   ROOT / "2026-05-14/2026-05-14_Purple Salmon Report Issue #136.pdf"),
    ("5/15 #137 plan → 7/8",   ROOT / "2026-05-15/2026-05-15_Purple Salmon Report Issue #137.pdf"),
    ("5/16 #138 plan → 9/10",  ROOT / "2026-05-16/2026-05-16_Purple Salmon Report Issue #138.pdf"),
    ("5/17 #139 plan",         ROOT / "2026-05-17/2026-05-17_Purple Salmon Report Issue #139.pdf"),
]

total_net = 0
total_days = 0
for label, path in days:
    if not path.exists():
        print(f"{label}: (not on disk)")
        continue
    r = PdfReader(str(path))
    page1 = (r.pages[0].extract_text() or "")
    # Look in POSTMORTEM section for "+$N NET" or "P/L: +$N"
    nets = re.findall(r"\+?\$?(\d+)\s+(?:HYPOTHETICAL\s+)?NET", page1, re.I)
    profile = re.findall(r"(\d+)\s*FOR\s*(\d+)", page1, re.I)
    score = "?"
    if profile:
        score = f"{profile[0][0]}/{profile[0][1]}"
    net = nets[0] if nets else "?"
    if net != "?":
        total_net += int(net)
        total_days += 1
    line = f"{label:<28} score={score:<5} +${net}"
    sys.stdout.buffer.write((line + "\n").encode("utf-8"))

if total_days:
    avg = total_net / total_days
    print(f"\n{'='*60}")
    print(f"Total: +${total_net} over {total_days} days, avg +${avg:.0f}/day")
    print(f"On Maxwell's hypothetical $10k:  {avg/100:.2f}% per day average")
    print(f"Scaled to $100:                  +${avg/100:.2f}/day average")
    print(f"Annualized 250 trading days:     {(1+avg/10000)**250-1:.1%} compound (or +${avg/100*250:.0f} linear on $100)")
