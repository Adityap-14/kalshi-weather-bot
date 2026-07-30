"""Extract Maxwell's self-reported daily net P&L + protocol version from all PDFs.

Answers: is Max cumulatively positive (by his OWN numbers), and does the system
improve over protocol versions? READ-ONLY text extraction.
"""

import glob
import os
import re

import fitz

REPORTS = r"C:\Reports\PurpleSalmon"


def norm(s):
    return s.replace("−", "-").replace("–", "-")


def main():
    import statistics as st
    reviewed = {}   # reviewed_issue -> net (authoritative, from post-mortem header)
    proto_by_issue = {}
    for f in glob.glob(os.path.join(REPORTS, "**", "*.pdf"), recursive=True):
        if not re.search(r"salmon|issue", f, re.I):
            continue
        try:
            doc = fitz.open(f)
            txt = norm("".join(p.get_text() for p in doc))
            doc.close()
        except Exception:
            continue
        # POST-MORTEM header: "ISSUE #151 POST-MORTEM ... -$22.85"
        for m in re.finditer(r"ISSUE\s*#?(\d+)\s*POST-?MORTEM(.{0,120})", txt, re.I):
            iss = int(m.group(1))
            mm = re.search(r"([+-])\$([0-9]+\.?[0-9]*)", m.group(2))
            if mm:
                reviewed[iss] = (-1 if mm.group(1) == "-" else 1) * float(mm.group(2))
        # protocol version of the doc itself
        im = re.search(r"[Ii]ssue\s*#?(\d+)", os.path.basename(f)) or re.search(r"ISSUE\s*#?(\d+)", txt)
        pv = [int(x) for x in re.findall(r"\bV(\d+)\b", txt) if x.isdigit() and int(x) <= 20]
        if im and pv:
            proto_by_issue[int(im.group(1))] = max(pv)

    print("Authoritative daily net (from POST-MORTEM headers, mapped to reviewed issue):")
    print("issue   net        cumulative")
    cum = 0.0
    nets = []
    for iss in sorted(reviewed):
        cum += reviewed[iss]
        nets.append(reviewed[iss])
        print(f"#{iss:<5} {reviewed[iss]:+8.2f}   {cum:+8.2f}")
    print()
    if nets:
        wins = [n for n in nets if n > 0]
        losses = [n for n in nets if n < 0]
        print(f"days: {len(nets)}  ({len(wins)} win / {len(losses)} loss)  CUMULATIVE {cum:+.2f}")
        if wins and losses:
            print(f"avg win {st.mean(wins):+.2f}  vs  avg loss {st.mean(losses):+.2f}")
        print(f"protocol versions over time: {sorted(set(proto_by_issue.values()))}")


if __name__ == "__main__":
    main()
