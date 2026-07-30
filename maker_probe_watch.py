"""Watch the maker_probe order(s); Telegram-ping ONCE when filled + log post-fill drift.

Read-only against Kalshi (get_fills). Runs on a schedule. For each probe order in
maker-probe.jsonl, it logs the current bid/ask each run (drift), and the first time
it sees the order filled it sends a Telegram alert (once, idempotent via state file).
"""
import json, datetime as dt, os, sys
from kalshi_auth import KalshiClient
from structural_short_logger import top_of_book
import notify

import paths
REP = str(paths.REPORTS)
PROBE = os.path.join(REP, "maker-probe.jsonl")
STATE = os.path.join(REP, "maker-probe-state.json")
DRIFT = os.path.join(REP, "maker-probe-drift.jsonl")


def _scoreboard():
    try:
        import maker_drift_score
        maker_drift_score.build()
    except Exception as e:
        print(f"[maker_watch] drift scoreboard skipped: {e}")


def main():
    if not os.path.exists(PROBE):
        print("[maker_watch] no probe orders yet")
        _scoreboard()                      # still emit the (empty) scoreboard
        return 0
    probes = [json.loads(l) for l in open(PROBE, encoding="utf-8") if l.strip()]
    state = json.load(open(STATE, encoding="utf-8")) if os.path.exists(STATE) else {}
    notified = set(state.get("notified", []))
    c = KalshiClient()
    fills = (c.get_fills(limit=100) or {}).get("fills") or []
    by_oid = {}
    for f in fills:
        by_oid.setdefault(f.get("order_id"), []).append(f)
    for p in probes:
        try:
            oid = p["order"]["order"]["order_id"]
        except Exception:
            continue
        tk = p["ticker"]
        bid, ask, depth = top_of_book(tk)
        with open(DRIFT, "a", encoding="utf-8") as fp:
            fp.write(json.dumps({"ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                                 "ticker": tk, "oid": oid, "bid": bid, "ask": ask,
                                 "filled": oid in by_oid}) + "\n")
        if oid in by_oid and oid not in notified:
            fl = by_oid[oid]
            fc = sum(float(x.get("count", 1)) for x in fl)
            fpx = fl[0].get("yes_price") or p["price"]
            notify.send(f"\U0001F7E2 MAKER PROBE FILLED\n{p['city']} {tk.split('-')[-1]} @ {fpx}c x{fc:.0f}\n"
                        f"bid/ask now: {bid}/{ask}  (entry book {p['entry_bid']}/{p['entry_ask']})")
            notified.add(oid)
            print(f"[maker_watch] FILLED + pinged: {tk}")
    state["notified"] = list(notified)
    json.dump(state, open(STATE, "w", encoding="utf-8"))
    print(f"[maker_watch] checked {len(probes)} probe(s), {len(notified)} filled")
    _scoreboard()                          # regenerate post-fill drift scoreboard (read-only)
    return 0


if __name__ == "__main__":
    sys.exit(main())
