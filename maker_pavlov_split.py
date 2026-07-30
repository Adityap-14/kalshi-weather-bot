"""maker_pavlov_split.py — KILL-TEST: does resting maker bids on PAVLOV's predicted
buckets beat resting them on ALL liquid buckets? READ-ONLY, $0.

Premise under test: the one surviving maker thread is SPREAD CAPTURE, which is
independent of any forecast. Pavlov's box/favorite picks were already shown to be
fairly priced as a TAKER (buying his favorite leg ~ -35c; his accuracy is in the
price). This asks the narrower question: does maker execution ON HIS BUCKETS have
better economics — wider capturable spread, less adverse selection, higher win% on
fills — than a GENERIC maker that rests on every two-sided bucket?

Decision rule (pre-committed):
  Pavlov-set maker EV  >>  non-Pavlov maker EV  (gap > ~2 SE)  -> the forecast adds
      real maker lift; worth scoping "make on Maxwell's buckets".
  Pavlov-set maker EV  <=  non-Pavlov  (within noise)          -> forecast adds
      nothing to the maker edge -> DEAD; stick with the generic maker question that
      the live probe is already measuring.

Method mirrors maker_backtest.py EXACTLY (rest bid T_H h pre-close, drift-classified
fills, held to settlement, maker fee 1/4 taker) so the two columns are comparable.
Pavlov buckets: pavlov-favorite-leg.jsonl (his single directional pick) +
pavlov-agent-settled.jsonl (box legs).
"""
from __future__ import annotations
import glob, json, math, os, statistics as st
from collections import defaultdict
import big_backtest as bb
import maker_backtest as mb

REP = r"C:\Reports\PurpleSalmon"
CACHE = os.path.join(REP, "kalshi_history")
FAV_LEDGER = os.path.join(REP, "pavlov-favorite-leg.jsonl")
BOX_LEDGER = os.path.join(REP, "pavlov-agent-settled.jsonl")
CITY_SERIES = __import__("pavlov_agent_settle").CITY_SERIES
MONTHS = {m: i for i, m in enumerate(
    ["JAN", "FEB", "MAR", "APR", "MAY", "JUN",
     "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], 1)}


def iso_from_code(code: str) -> str | None:
    """KXHIGHCHI-26MAY31 -> '2026-05-31'."""
    tail = code.split("-")[-1]                 # 26MAY31
    if len(tail) < 7:
        return None
    yy, mon, dd = tail[:2], tail[2:5], tail[5:7]
    mo = MONTHS.get(mon)
    return f"20{yy}-{mo:02d}-{int(dd):02d}" if mo else None


def _buckets_from_leg(s: str) -> list[int]:
    """'75-76' -> [75]; tolerate single ints."""
    try:
        return [int(s.split("-")[0])]
    except (ValueError, AttributeError):
        return []


def pavlov_keys() -> set[tuple[str, str, int]]:
    """Set of (series, iso_date, floor_strike) Pavlov favored."""
    keys: set[tuple[str, str, int]] = set()
    for path, field in ((FAV_LEDGER, "fav_bucket"), (BOX_LEDGER, "legs")):
        if not os.path.exists(path):
            continue
        for ln in open(path, encoding="utf-8"):
            if not ln.strip():
                continue
            try:
                r = json.loads(ln)
            except json.JSONDecodeError:
                continue
            series = CITY_SERIES.get(r.get("city"))
            date = r.get("date")
            if not series or not date:
                continue
            legs = r[field] if field == "legs" else [r.get(field)]
            for leg in (legs or []):
                for fl in _buckets_from_leg(leg):
                    keys.add((series, date, fl))
    return keys


def collect_rows() -> list[dict]:
    """Every two-sided bucket maker-row (same filter as maker_backtest), tagged
    with whether it is in the Pavlov set."""
    keys = pavlov_keys()
    rows = []
    for f in glob.glob(os.path.join(CACHE, "*", "*.json")):
        try:
            ev = json.load(open(f, encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        ms = ev.get("markets") or []
        ct = bb.close_ts(ms)
        if not ct:
            continue
        series = os.path.basename(f).split("-")[0]
        iso = iso_from_code(os.path.basename(f).replace(".json", ""))
        for m in ms:
            if m.get("strike_type") != "between" or m.get("floor_strike") is None:
                continue
            cs = m.get("candles") or []
            ask, bid = bb.ask_bid_at(cs, ct - mb.T_H * 3600)
            _, bid_later = bb.ask_bid_at(cs, ct - mb.LATER_H * 3600)
            if None in (ask, bid) or not (0 < bid < ask < 100):
                continue
            spread = ask - bid
            if spread < mb.MIN_SPREAD or bid < 3:
                continue
            payout = 100 if m.get("result") == "yes" else 0
            drift = (bid_later - bid) if bid_later is not None else 0
            rows.append({
                "bid": bid, "ask": ask, "spread": spread, "won": payout == 100,
                "drift": drift,
                "maker_pl": payout - bid - mb.maker_fee(bid),
                "taker_pl": payout - ask - mb.taker_fee(ask),
                "pavlov": (series, iso, int(m["floor_strike"])) in keys,
            })
    return rows


def stat(rows: list[dict], key: str = "maker_pl") -> tuple[int, float, float]:
    """(n, mean, t) where t = mean / SE."""
    n = len(rows)
    if not n:
        return 0, float("nan"), 0.0
    xs = [r[key] for r in rows]
    mean = st.mean(xs)
    se = (st.pstdev(xs) / math.sqrt(n)) if n > 1 else 0.0
    return n, mean, (mean / se if se else 0.0)


def welch_t(a: list[float], b: list[float]) -> float:
    if len(a) < 2 or len(b) < 2:
        return 0.0
    va, vb = st.pvariance(a) / len(a), st.pvariance(b) / len(b)
    denom = math.sqrt(va + vb)
    return ((st.mean(a) - st.mean(b)) / denom) if denom else 0.0


def main():
    rows = collect_rows()
    if not rows:
        print("no two-sided buckets in cache"); return
    pav = [r for r in rows if r["pavlov"]]
    non = [r for r in rows if not r["pavlov"]]
    print(f"Two-sided maker rows: {len(rows)}  (Pavlov-set {len(pav)}, non-Pavlov {len(non)})")
    print(f"Pavlov pick-keys matched to cache: "
          f"{len({(r['bid'],r['ask']) for r in pav}) and 'see N above'}\n")

    print(f"{'group':<16}{'N':>5}{'makerEV':>10}{'t':>7}{'takerEV':>10}{'win%':>7}{'spread':>8}")
    for name, g in (("ALL buckets", rows), ("PAVLOV set", pav), ("non-Pavlov", non)):
        if not g:
            continue
        n, mev, mt = stat(g, "maker_pl")
        _, tev, _ = stat(g, "taker_pl")
        win = 100 * st.mean(1 if r["won"] else 0 for r in g)
        sp = st.mean(r["spread"] for r in g)
        print(f"{name:<16}{n:>5}{mev:>+9.1f}c{mt:>6.1f}{tev:>+9.1f}c{win:>6.0f}%{sp:>7.1f}c")

    tt = welch_t([r["maker_pl"] for r in pav], [r["maker_pl"] for r in non])
    diff = (st.mean(r["maker_pl"] for r in pav) - st.mean(r["maker_pl"] for r in non)) \
        if pav and non else float("nan")
    print(f"\nPavlov - non-Pavlov maker EV gap: {diff:+.1f}c   Welch t = {tt:+.2f}")

    # adverse-selection diagnostic: among REALISTIC fills (bid flat/down), is Pavlov better?
    print("\nREALISTIC fills only (drift<1, i.e. you'd actually be filled):")
    for name, g in (("PAVLOV set", pav), ("non-Pavlov", non)):
        real = [r for r in g if r["drift"] < 1]
        n, mev, mt = stat(real, "maker_pl")
        if n:
            win = 100 * st.mean(1 if r["won"] else 0 for r in real)
            print(f"  {name:<14}N={n:>4}  makerEV {mev:+.1f}c (t {mt:.1f})  win {win:.0f}%")

    # by price band
    print("\nBy price band (maker EV, all fills):")
    print(f"  {'band':<9}{'Pav N':>6}{'Pav EV':>9}{'non N':>7}{'non EV':>9}")
    for lo, hi in mb.BANDS:
        p = [r for r in pav if lo <= r["bid"] < hi]
        nb = [r for r in non if lo <= r["bid"] < hi]
        if p or nb:
            pe = f"{st.mean(r['maker_pl'] for r in p):+.1f}c" if p else "—"
            ne = f"{st.mean(r['maker_pl'] for r in nb):+.1f}c" if nb else "—"
            print(f"  {lo}-{hi:<5}{len(p):>6}{pe:>9}{len(nb):>7}{ne:>9}")

    print("\nRead: Pavlov-set maker EV must clear non-Pavlov by > ~2x its gap-SE "
          "(Welch |t|>2) to claim the forecast adds maker lift. Within noise / "
          "below => 'make on Maxwell's buckets' adds nothing over a generic maker. "
          "N is small (Pavlov ledgers ~100 picks, minus cache misses) => low power; "
          "treat a null as 'no evidence of lift', and a positive as needing forward "
          "confirmation before any size.")


if __name__ == "__main__":
    main()
