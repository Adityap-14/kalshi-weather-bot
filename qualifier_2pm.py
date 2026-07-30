"""2pm-QUALIFIER forward logger + backtest (one tool, READ-ONLY $0).

Strategy (from the intraday backtest): WATCH the morning Pavlov scan; do nothing; at 2pm CDT
(19:00 UTC) ENTER a box only if the running-high has climbed INTO the box AND the box ask is
still < THRESH (not yet fully priced); hold to settle. In-box+affordable was the only +EV cell
found (~+4c/box, N=7) — this logs it forward to grow N past noise.

Deterministic reconstruction from the pipeline's own logs (pavlov-agent.jsonl watchlist +
kalshi-history price path + forecast-history temp path), settled vs pavlov-agent-settled.jsonl.
Backfills every historical day AND picks up new days on each run. Idempotent (full rewrite).
Writes C:\\Reports\\PurpleSalmon\\2pm-qualifier.jsonl + 2pm-qualifier-scoreboard.md.
"""
import json, glob, os, datetime as dt

ROOT = r"C:\Reports\PurpleSalmon"
LEDGER = os.path.join(ROOT, "2pm-qualifier.jsonl")
SCORE = os.path.join(ROOT, "2pm-qualifier-scoreboard.md")
CHECK_HH = 19          # 19:00 UTC = 2pm CDT
THRESH = 90            # qualifier: in-box AND box ask < THRESH


def load(p):
    return [json.loads(l) for l in open(p, encoding="utf-8") if l.strip()]


def last_at(path, ts):
    v = None
    for r in path:
        if r[0] <= ts:
            v = r
        else:
            break
    return v


def build():
    outcome = {(s["date"], s["city"]): s for s in load(os.path.join(ROOT, "pavlov-agent-settled.jsonl"))}
    rows = []
    for daydir in sorted(glob.glob(os.path.join(ROOT, "2026-*"))):
        date = os.path.basename(daydir)
        pa = os.path.join(daydir, "pavlov-agent.jsonl")
        kh = os.path.join(daydir, "kalshi-history.jsonl")
        fh = os.path.join(daydir, "forecast-history.jsonl")
        if not all(os.path.exists(x) for x in (pa, kh, fh)):
            continue
        snaps = load(pa)
        if not snaps:
            continue
        takes = snaps[0].get("takes", [])            # morning watchlist
        pp = {}
        for r in load(kh):
            pp.setdefault(r["ticker"], []).append((r["ts"], r.get("yes_ask_cents")))
        for k in pp:
            pp[k].sort()
        tp = {}
        for r in load(fh):
            tp.setdefault(r["city"], []).append((r["ts"], r.get("peak_so_far_f")))
        for k in tp:
            tp[k].sort()
        tgt = f"{date}T{CHECK_HH:02d}:00:00"
        for t in takes:
            city = t["city"]
            legs = t.get("legs", [])
            if len(legs) != 2 or any(l.get("ticker") is None or l.get("floor_f") is None or l.get("ceiling_f") is None for l in legs):
                continue
            box_ask, ok, oldest_ts = 0, True, None
            for l in legs:
                r = last_at(pp.get(l["ticker"], []), tgt)
                if not r or r[1] is None:
                    ok = False
                    break
                box_ask += r[1]
                if oldest_ts is None or r[0] < oldest_ts:
                    oldest_ts = r[0]
            if not ok:
                continue
            # 7/5 STALENESS GATE: the original 7 "qualifiers" priced at snapshots 340-523 MIN old
            # (morning prices + afternoon information = lookahead; real in-box boxes had repriced
            # to ~100c). A 2pm ask only counts if the snapshot is fresh.
            import datetime as _dt
            ask_age_min = (_dt.datetime.fromisoformat(tgt) - _dt.datetime.fromisoformat(oldest_ts)).total_seconds() / 60
            fresh = ask_age_min <= 20
            lo = min(l["floor_f"] for l in legs)
            hi = max(l["ceiling_f"] for l in legs)
            ph = last_at(tp.get(city, []), tgt)
            rh = ph[1] if ph else None
            # in-box = high sits in EITHER leg (boxes can be split/non-adjacent, so don't use lo..hi)
            in_box = rh is not None and any(l["floor_f"] <= rh <= l["ceiling_f"] for l in legs)
            qualifier = in_box and box_ask < THRESH and fresh
            settled = outcome.get((date, city))
            won = settled["won"] if settled else None
            net = None
            if qualifier and won is not None:
                net = (100 - box_ask) if won else (-box_ask)
            rows.append(dict(date=date, city=city, box=f"{lo}-{hi}", box_ask_2pm=box_ask,
                             ask_age_min=round(ask_age_min), fresh=fresh,
                             running_high=rh, in_box=in_box, qualifier=qualifier,
                             settled=won is not None, won=won, net_cents=net))
    return rows


def scoreboard(rows):
    watch = len(rows)
    q = [r for r in rows if r["qualifier"]]
    qs = [r for r in q if r["settled"] and r["net_cents"] is not None]
    L = ["# 2pm-Qualifier — Forward Log (watch AM, enter in-box + <%dc at 2pm CDT, hold)" % THRESH, "",
         f"_Generated {dt.datetime.now().isoformat(timespec='seconds')} · rule: running-high IN box AND box ask < {THRESH}c at 19:00 UTC_", ""]
    if qs:
        nets = [r["net_cents"] for r in qs]
        w = sum(1 for r in qs if r["won"])
        import math
        ev = sum(nets) / len(qs)
        sd = (sum((x - ev) ** 2 for x in nets) / (len(qs) - 1)) ** .5 if len(qs) > 1 else 0
        sig = ev / (sd / math.sqrt(len(qs))) if sd else 0
        L.append(f"- **QUALIFIERS settled: {len(qs)}**  ·  win {100*w/len(qs):.0f}%  ·  avg cost {sum(r['box_ask_2pm'] for r in qs)/len(qs):.0f}c  ·  **EV {ev:+.1f}c/box · {sig:.1f}σ**  ·  tot {sum(nets)/100:+.2f}$")
    else:
        L.append("- no settled qualifiers yet")
    L += [f"- watchlist boxes with 2pm data: {watch} · qualified (in-box & <{THRESH}c): {len(q)} · pending settle: {len(q)-len(qs)}",
          "", "## Recent qualifiers", "", "| Date | City | Box | 2pm ask | run-high | won | net¢ |",
          "|---|---|---|---|---|---|---|"]
    for r in [x for x in q][-20:]:
        L.append(f"| {r['date']} | {r['city']} | {r['box']} | {r['box_ask_2pm']}c | {r['running_high']} | {r['won']} | {r['net_cents']} |")
    with open(SCORE, "w", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")


def main():
    rows = build()
    with open(LEDGER, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")
    scoreboard(rows)
    q = [r for r in rows if r["qualifier"] and r["settled"]]
    print(f"[2pm-qualifier] watchlist={len(rows)} qualifiers={sum(1 for r in rows if r['qualifier'])} settled={len(q)}")
    if q:
        nets = [r["net_cents"] for r in q]
        print(f"  settled qualifiers: N={len(q)} win={100*sum(1 for r in q if r['won'])/len(q):.0f}% EV={sum(nets)/len(q):+.1f}c tot={sum(nets)/100:+.2f}$")
    print(f"  -> {LEDGER}\n  -> {SCORE}")


if __name__ == "__main__":
    main()
