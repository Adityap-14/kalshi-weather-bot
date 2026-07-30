"""Fix the 3 peak flaws + add Pavlov confluence, head-to-head vs base. READ-ONLY.

Filters on the base peak OOS signals:
  boundary-safe: running_max comfortably INSIDE the bucket (floor+0.4 <= rm <= cap-0.4)
                 -> kills the rounding-roulette losses (e.g. ATL rm 84.2 in 83-84 = outside).
  ask-band:      30 <= ask <= 55  (skip locked-expensive + hopeless-cheap).
  pavlov-agree:  Pavlov fired same date+city AND his fav_bucket overlaps the peak bucket.
Reports N / win% / EV / sigma for base and each filter, then ALL combined.
"""
import json, math, statistics as st
import paths


def load(name, base_only=False):
    out = []
    p = paths.REPORTS / name
    for ln in p.read_text(encoding="utf-8").splitlines():
        if not ln.strip():
            continue
        try:
            r = json.loads(ln)
        except json.JSONDecodeError:
            continue
        if base_only and r.get("variant", "base") != "base":
            continue
        out.append(r)
    return out


def parse_bucket(s):
    try:
        a, b = str(s).replace("F", "").split("-")
        return float(a), float(b)
    except (ValueError, AttributeError):
        return None


def stat(label, rows):
    rows = [r for r in rows if r.get("won") is not None and r.get("net_cents") is not None]
    n = len(rows)
    if n == 0:
        print(f"{label:<28} N=0"); return
    wr = 100 * sum(1 for r in rows if r["won"]) / n
    ev = st.mean(r["net_cents"] for r in rows)
    sd = st.pstdev(r["net_cents"] for r in rows) if n > 1 else 0
    sig = ev / (sd / math.sqrt(n)) if sd else 0
    print(f"{label:<28} N={n:<4} win {wr:>3.0f}%  EV {ev:>+6.1f}c  ({sig:>+4.1f}sig)")


def main():
    peak = [r for r in load("peak-signals.jsonl", base_only=True)
            if r.get("ask") is not None and r.get("floor") is not None]
    # pavlov lookup: (date, city) -> list of (flo, cap)
    pav = {}
    for r in load("pavlov-favorite-leg.jsonl"):
        b = parse_bucket(r.get("fav_bucket"))
        if b:
            pav.setdefault((r.get("date"), r.get("city")), []).append(b)

    def boundary_safe(r):
        rm = r.get("running_max_f")
        return rm is not None and (r["floor"] + 0.4) <= rm <= (r["cap"] - 0.4)

    def ask_band(r):
        return 30 <= r["ask"] <= 55

    def pavlov_agree(r):
        for flo, cap in pav.get((r.get("date"), r.get("city")), []):
            if not (cap < r["floor"] or flo > r["cap"]):   # overlap
                return True
        return False

    print(f"peak base signals: {len(peak)}  ·  pavlov city-days: {len(pav)}\n")
    stat("base (all)", peak)
    stat("fix1: boundary-safe", [r for r in peak if boundary_safe(r)])
    stat("fix2: ask 30-55", [r for r in peak if ask_band(r)])
    stat("fix3: pavlov agrees", [r for r in peak if pavlov_agree(r)])
    stat("ALL fixes + pavlov", [r for r in peak if boundary_safe(r) and ask_band(r) and pavlov_agree(r)])
    print("\n(watch N collapse as filters stack — too few = overfit/noise, not edge.)")


if __name__ == "__main__":
    main()
