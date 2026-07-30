"""Backtest the damage-control filters on BOTH peak ledgers. READ-ONLY.

Applies candidate filters (drop expensive ask>=80 / drop scorch floor>=95 / edge band)
to the archive forward ledger (peak-signals.jsonl base, big sample) AND the live ledger
(realtime-peak-paper.jsonl, small but real). A filter is only credible if it helps on
BOTH -- helping only the live 44 = overfitting the sample we already eyeballed.

Sigma is computed from the actual net-P&L spread (pstdev/sqrt(n)), not a binomial approx.
Uses each ledger's own recorded net_cents (no fee re-assumptions).
"""
import json, math, statistics as st
import paths

FILTERS = [
    ("base (all)",            lambda r: True),
    ("drop ask>=80",          lambda r: r["ask"] < 80),
    ("drop scorch floor>=95", lambda r: r["floor"] < 95),
    ("drop ask>=80 + scorch", lambda r: r["ask"] < 80 and r["floor"] < 95),
    ("edge band ask 10-55",   lambda r: 10 <= r["ask"] <= 55),
]


def load(name, base_only):
    p = paths.REPORTS / name
    if not p.exists():
        return []
    out = []
    for ln in p.read_text(encoding="utf-8").splitlines():
        if not ln.strip():
            continue
        try:
            r = json.loads(ln)
        except json.JSONDecodeError:
            continue
        if base_only and r.get("variant", "base") != "base":
            continue
        if r.get("won") is None or r.get("ask") is None or r.get("net_cents") is None:
            continue
        if r.get("floor") is None:
            continue
        out.append(r)
    return out


def show(title, rows):
    print(f"\n=== {title}  (settled N={len(rows)}) ===")
    print(f"{'filter':<24}{'N':>4}{'win%':>6}{'ask':>5}{'EV¢':>7}{'sigma':>7}{'tot$':>8}")
    for label, pred in FILTERS:
        rs = [r for r in rows if pred(r)]
        if not rs:
            print(f"{label:<24}{0:>4}")
            continue
        n = len(rs)
        wr = 100 * sum(1 for r in rs if r["won"]) / n
        ev = st.mean(r["net_cents"] for r in rs)
        sd = st.pstdev(r["net_cents"] for r in rs) if n > 1 else 0
        sig = ev / (sd / math.sqrt(n)) if sd else 0
        tot = sum(r["net_cents"] for r in rs) / 100
        ak = st.mean(r["ask"] for r in rs)
        print(f"{label:<24}{n:>4}{wr:>5.0f}%{ak:>5.0f}{ev:>+7.1f}{sig:>+7.1f}{tot:>+8.2f}")


if __name__ == "__main__":
    arch = load("peak-signals.jsonl", base_only=True)
    live = load("realtime-peak-paper.jsonl", base_only=False)
    show("ARCHIVE forward ledger (base detector, big sample)", arch)
    show("LIVE free-feed ledger (small, real)", live)
    print("\nRead: a filter is real only if EV+sigma improve on BOTH. Live-only gains = overfit.")
