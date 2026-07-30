"""Score shadow strategies against the raw baseline.

Reads shadow-trades.jsonl (from shadow_log.py), fetches the ACTUAL Kalshi
settlement for each shadow trade, and ranks every strategy's edge vs
'raw_maxwell'. A strategy graduates to live only when it beats raw with
statistical significance.

Edge = mean(won - entry_price). Usage: python shadow_score.py [--min-n 30]
Output: C:\\Reports\\PurpleSalmon\\shadow-scoreboard.md
"""
from __future__ import annotations

import argparse
import json
import statistics
from collections import defaultdict
from pathlib import Path

from replay import fetch_settlements

REPORTS = Path(r"C:\Reports\PurpleSalmon")
SHADOW_LOG = REPORTS / "shadow-trades.jsonl"
BASELINE = "raw_maxwell"


def _stats(rows: list[dict]) -> dict | None:
    n = len(rows)
    if n == 0:
        return None
    wins = sum(r["won"] for r in rows)
    edges = [r["edge"] for r in rows]
    me = statistics.mean(edges)
    sd = statistics.stdev(edges) if n > 1 else 0.0
    se = sd / (n ** 0.5) if n > 1 else 0.0
    return {"n": n, "winrate": wins / n, "edge": me, "t": (me / se if se else 0.0),
            "pnl": sum(r["pnl_c"] for r in rows) / 100.0,
            "avg_entry": sum(r["entry_c"] for r in rows) / n}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--min-n", type=int, default=30, help="min samples to graduate a strategy")
    ap.add_argument("--fee-c", type=float, default=1.0)
    args = ap.parse_args()

    rows = []
    if SHADOW_LOG.exists():
        rows = [json.loads(l) for l in SHADOW_LOG.read_text(encoding="utf-8").splitlines() if l.strip()]

    settle_cache: dict[str, dict] = {}
    by_strat: dict[str, list] = defaultdict(list)
    pending = 0
    for r in rows:
        evt = r["ticker"].rsplit("-", 1)[0]
        if evt not in settle_cache:
            settle_cache[evt] = fetch_settlements(evt)
        sv = settle_cache[evt].get(r["ticker"])
        if sv is None:
            pending += 1
            continue  # not settled yet
        won = 1 if sv == 10000 else 0
        r["won"] = won
        r["edge"] = won - r["entry_c"] / 100.0
        r["pnl_c"] = (100 if won else 0) - r["entry_c"] - 2 * args.fee_c
        by_strat[r["strategy"]].append(r)

    raw = _stats(by_strat.get(BASELINE, []))

    lines = ["# Shadow strategy scoreboard", ""]
    lines.append(f"_Settled shadow trades: {sum(len(v) for v in by_strat.values())} | pending settlement: {pending}_")
    lines.append("")
    lines.append("| strategy | N | win% | avg entry | edge | t | P&L | edge vs raw |")
    lines.append("|----------|---|------|-----------|------|---|-----|-------------|")
    for s in sorted(by_strat, key=lambda x: (x != BASELINE, x)):
        st = _stats(by_strat[s])
        vs = "—" if (s == BASELINE or not raw) else f"{st['edge'] - raw['edge']:+.3f}"
        lines.append(f"| {s} | {st['n']} | {st['winrate']:.0%} | {st['avg_entry']:.1f}c | "
                     f"{st['edge']:+.3f} | {st['t']:.2f} | {st['pnl']:+.2f} | {vs} |")

    lines += ["", "## Graduation check (beat raw with significance → implement)"]
    if not raw:
        lines.append("- No baseline (raw_maxwell) data yet.")
    else:
        for s in sorted(by_strat):
            if s == BASELINE:
                continue
            st = _stats(by_strat[s])
            delta = st["edge"] - raw["edge"]
            if st["n"] >= args.min_n and delta > 0 and st["t"] >= 2:
                lines.append(f"- ✅ **{s}**: beats raw by {delta:+.3f} edge, N={st['n']}, t={st['t']:.2f} — **candidate to implement.**")
            else:
                why = []
                if st["n"] < args.min_n:
                    why.append(f"N={st['n']}<{args.min_n}")
                if delta <= 0:
                    why.append(f"edge vs raw {delta:+.3f}")
                if st["t"] < 2:
                    why.append(f"t={st['t']:.2f}<2")
                lines.append(f"- ⏳ {s}: not yet ({', '.join(why)})")

    out = REPORTS / "shadow-scoreboard.md"
    out.write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))
    print(f"\nwrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
