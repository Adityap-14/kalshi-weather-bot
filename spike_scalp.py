"""Spike/gap-reversion scalp test (day-trader frame). READ-ONLY.

Weather buckets are thin -> a flow can spike/gap the price. Day-trade thesis: fade the
spike, scalp the reversion. We scan the intraday tick tape (kalshi-history) for fast
mid-price moves, then measure (1) how much they revert, and (2) the net of an actual
fade round-trip (which pays the spread TWICE). If reversion > round-trip cost, edge.

CAVEAT: retail tick granularity (~10-15 min) may be too coarse to catch the spike
before bots fade it — in which case 'no reversion left' is itself the finding.
"""

from __future__ import annotations

import json
import statistics as st
from collections import defaultdict

import confluence_backtest as cb

THRESH = 8       # cents move to call a spike
WINDOW = 1200    # seconds: spike must form within this
REVERT = 1800    # seconds: measure reversion this long after


def load_series(path):
    """ticker -> sorted [(ts, bid, ask)]."""
    out = defaultdict(list)
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            ts = cb._parse_ts(r.get("ts")); tk = r.get("ticker")
            b = r.get("yes_bid_cents"); a = r.get("yes_ask_cents")
            if ts and tk and b is not None and a is not None and 0 < a < 100:
                out[tk].append((ts.timestamp(), b, a))
    for tk in out:
        out[tk].sort()
    return out


def main():
    days = [d for d in cb.discover_days() if (d / "kalshi-history.jsonl").exists()]
    reverts = []      # (reversion_cents, fade_net_cents, date)
    n_spikes = 0
    for day in days:
        series = load_series(day / "kalshi-history.jsonl")
        for tk, ser in series.items():
            mids = [(t, (b + a) / 2, b, a) for t, b, a in ser]
            for i in range(len(mids)):
                ti, mi, bi, ai = mids[i]
                # find a point ~WINDOW before
                j = None
                for k in range(i - 1, -1, -1):
                    if ti - mids[k][0] >= WINDOW:
                        j = k; break
                if j is None:
                    continue
                move = mi - mids[j][1]
                if abs(move) < THRESH:
                    continue
                # reversion point ~REVERT after
                kk = None
                for k in range(i + 1, len(mids)):
                    if mids[k][0] - ti >= REVERT:
                        kk = k; break
                if kk is None:
                    continue
                m_later, b_later, a_later = mids[kk][1], mids[kk][2], mids[kk][3]
                n_spikes += 1
                if move > 0:   # up-spike: fade = sell now (at bid bi), buy back later (at ask a_later)
                    reversion = mi - m_later
                    fade_net = bi - a_later - cb._fee_cents(bi) - cb._fee_cents(a_later)
                else:          # down-spike: fade = buy now (at ask ai), sell later (at bid b_later)
                    reversion = m_later - mi
                    fade_net = b_later - ai - cb._fee_cents(ai) - cb._fee_cents(b_later)
                reverts.append((reversion, fade_net, day.name))
    report(reverts, n_spikes)


def report(reverts, n_spikes):
    L = ["# Spike / Gap Reversion Scalp (day-trade)", ""]
    L.append(f"Spikes detected (>= {THRESH}c move in {WINDOW//60}min): {len(reverts)}. "
             f"Reversion measured {REVERT//60}min later.")
    if not reverts:
        open(r"C:\Reports\PurpleSalmon\spike-scalp-report.md", "w").write("\n".join(L)); print("no spikes"); return
    rev = [r[0] for r in reverts]; fade = [r[1] for r in reverts]
    L.append("")
    L.append(f"- avg reversion toward pre-spike: **{st.mean(rev):+.1f}c** "
             f"(positive = mean-reverts; this is the raw scalp size before costs)")
    L.append(f"- avg FADE round-trip net (pays spread twice + fees): **{st.mean(fade):+.1f}c**")
    L.append(f"- fade profitable %: {100*sum(1 for x in fade if x>0)/len(fade):.0f}%")
    # train/test
    rd = sorted(reverts, key=lambda r: r[2]); m = len(rd) // 2
    for nm, rs in [("TRAIN", rd[:m]), ("TEST", rd[m:])]:
        L.append(f"- {nm}: avg reversion {st.mean(x[0] for x in rs):+.1f}c, fade net {st.mean(x[1] for x in rs):+.1f}c")
    L.append("")
    L.append("## Read")
    L.append("Reversion > 0 but fade net <= 0 => spikes DO mean-revert, but the round-trip "
             "spread eats it (or bots already faded it before our tick granularity sees it). "
             "Fade net clearly >0 in train AND test => a real day-trade scalp.")
    open(r"C:\Reports\PurpleSalmon\spike-scalp-report.md", "w", encoding="utf-8").write("\n".join(L))
    print("\n".join(L).replace("¢", "c").replace("=>", "=>").replace("−", "-").encode("ascii", "replace").decode())
    print("\nWrote spike-scalp-report.md")


if __name__ == "__main__":
    main()
