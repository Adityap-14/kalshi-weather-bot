"""Extract a learning digest from every Max PDF. READ-ONLY."""
import glob, os, re
import fitz

PDFS = sorted(glob.glob(r"C:\Reports\PurpleSalmon\2026-*\*.pdf"))
OUTDIR = r"C:\Reports\PurpleSalmon\pdf_text"
os.makedirs(OUTDIR, exist_ok=True)

KEY = re.compile(r"(lesson|learned|refine|mistake|post-mortem|postmortem|net p&l|net:|"
                 r"win rate|edge|methodology|hypothesis|protocol|version|V\d+ |A\d\b|"
                 r"sizing|kelly|drawdown|calibrat|why |should have|going forward|"
                 r"adjust|improve|update[ds]? the)", re.I)

def issue(fn):
    m = re.search(r"Issue #(\d+)", fn)
    return m.group(1) if m else "?"

def text_of(p):
    d = fitz.open(p)
    return "\n".join(pg.get_text() for pg in d)

digest = []
for p in PDFS:
    fn = os.path.basename(p)
    date = fn[:10]
    iss = issue(fn)
    try:
        txt = text_of(p)
    except Exception as e:
        digest.append(f"## #{iss} {date} -- EXTRACT FAIL {e}")
        continue
    # save full text
    safe = re.sub(r"[^0-9A-Za-z_-]", "_", f"{date}_{iss}")
    open(os.path.join(OUTDIR, f"{safe}.txt"), "w", encoding="utf-8").write(txt)
    ver = ", ".join(sorted(set(re.findall(r"\bV\d+(?:\.\d+)?\b", txt))))
    # pull distinctive key lines (dedup, trimmed)
    seen = set(); keep = []
    for ln in txt.split("\n"):
        s = ln.strip()
        if 25 < len(s) < 240 and KEY.search(s):
            k = s.lower()[:80]
            if k not in seen:
                seen.add(k); keep.append(s)
    digest.append(f"\n## #{iss}  {date}  [versions: {ver or '-'}]  ({len(txt)} chars)")
    for s in keep[:14]:
        digest.append(f"  - {s}")

out = os.path.join(OUTDIR, "_DIGEST.md")
open(out, "w", encoding="utf-8").write("\n".join(digest))
print(f"Extracted {len(PDFS)} PDFs -> {OUTDIR}")
print(f"Digest -> {out} ({sum(len(d) for d in digest)} chars)")
print("\n".join(digest[:2]))
