"""Backtest a meteorology-based rule on peak signals: does SOLAR TIMING predict the
breakout? The real daily high is ~mid/late afternoon; peaks called early (sun still
climbing) should break out more. READ-ONLY, uses peak-signals.jsonl diagnostics.

Fields: sig_hour_utc (UTC hour the peak was called), post_rise_f (degF temp rose AFTER
the signal — >0 = false peak / breakout coming), won, net_cents, ask.
"""
import json, math, statistics as st
import paths


def load_base():
    out = []
    for ln in (paths.REPORTS / "peak-signals.jsonl").read_text(encoding="utf-8").splitlines():
        if not ln.strip():
            continue
        try:
            r = json.loads(ln)
        except json.JSONDecodeError:
            continue
        if r.get("variant", "base") != "base":
            continue
        if r.get("won") is None or r.get("net_cents") is None or r.get("sig_hour_utc") is None:
            continue
        out.append(r)
    return out


def ev_sig(rows):
    n = len(rows)
    if not n:
        return None
    wr = 100 * sum(1 for r in rows if r["won"]) / n
    ev = st.mean(r["net_cents"] for r in rows)
    sd = st.pstdev(r["net_cents"] for r in rows) if n > 1 else 0
    sig = ev / (sd / math.sqrt(n)) if sd else 0
    pr = [r["post_rise_f"] for r in rows if r.get("post_rise_f") is not None]
    bk = 100 * sum(1 for x in pr if x > 0) / len(pr) if pr else float("nan")
    return n, wr, ev, sig, bk


def main():
    rows = load_base()
    print(f"base signals with timing+diagnostics: {len(rows)}\n")
    print("By signal hour (UTC) — does calling the peak later reduce breakouts?")
    print(f"{'sig hour':<10}{'N':>4}{'win%':>6}{'EV c':>7}{'sigma':>7}{'breakout%':>11}")
    for h in sorted(set(r["sig_hour_utc"] for r in rows)):
        s = ev_sig([r for r in rows if r["sig_hour_utc"] == h])
        if s and s[0] >= 5:
            n, wr, ev, sig, bk = s
            print(f"{h:<10}{n:>4}{wr:>5.0f}%{ev:>+6.1f}{sig:>+7.1f}{bk:>10.0f}%")
    # the met rule: solar peak ~21-23 UTC for US afternoons; test "only keep late" cutoffs
    print("\nMET RULE: keep only signals called at/after a solar-peak cutoff:")
    print(f"{'cutoff':<14}{'N':>4}{'win%':>6}{'EV c':>7}{'sigma':>7}{'breakout%':>11}")
    for cut in (19, 20, 21, 22, 23):
        s = ev_sig([r for r in rows if r["sig_hour_utc"] >= cut])
        if s:
            n, wr, ev, sig, bk = s
            print(f"fire >= {cut}UTC  {n:>4}{wr:>5.0f}%{ev:>+6.1f}{sig:>+7.1f}{bk:>10.0f}%")
    print("\nbreakout% should DROP and EV/sigma RISE if solar timing is a real, usable signal.")
    print("(but: market prices time-of-day too; and late21 variant already failed forward.)")


if __name__ == "__main__":
    main()
