"""Audit locked_in_detector accuracy.

For each historical day, read locked-in.json snapshots and cross-reference
with actual Kalshi settlements. Quantify:
- Locked-YES predictions: % that actually settled YES
- Locked-NO predictions: % that actually settled NO
- False positives (predicted YES, settled NO) — these would cost us in arbs

Output: prints per-day breakdown + cumulative stats.
"""
import json
from collections import defaultdict
from pathlib import Path

import requests

REPORTS = Path(r"C:\Reports\PurpleSalmon")


def fetch_settlements(event_ticker: str) -> dict[str, int | None]:
    try:
        r = requests.get(f"https://api.elections.kalshi.com/v1/events/{event_ticker}",
                         timeout=10, headers={"Accept": "application/json"})
        if r.status_code != 200:
            return {}
        data = r.json()
        markets = (data.get("event") or data).get("markets") or []
        return {
            (m.get("ticker_name") or m.get("ticker") or ""):
                m.get("settlement_value_centicents")
            for m in markets
        }
    except Exception:
        return {}


def main() -> None:
    by_date_stats = defaultdict(lambda: {
        "locked_yes_total": 0,
        "locked_yes_correct": 0,
        "locked_yes_wrong": 0,
        "locked_yes_pending": 0,
        "locked_no_total": 0,
        "locked_no_correct": 0,
        "locked_no_wrong": 0,
        "locked_no_pending": 0,
    })

    events_to_fetch = set()

    # Pass 1: collect all locked-in predictions
    snapshots = []
    for f in sorted(REPORTS.glob("*/locked-in.json")):
        dn = f.parent.name
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        for entry in d.get("locked_yes") or []:
            tkr = entry.get("ticker")
            if tkr:
                events_to_fetch.add(tkr.rsplit("-", 1)[0])
                snapshots.append((dn, "YES", tkr))
        for entry in d.get("locked_no") or []:
            tkr = entry.get("ticker")
            if tkr:
                events_to_fetch.add(tkr.rsplit("-", 1)[0])
                snapshots.append((dn, "NO", tkr))

    print(f"Locked-in predictions: {len(snapshots)} (YES + NO)")
    print(f"Fetching {len(events_to_fetch)} unique events from Kalshi...")

    # Pass 2: settlements
    settlements: dict[str, dict[str, int]] = {}
    for evt in events_to_fetch:
        settlements[evt] = fetch_settlements(evt)

    # Pass 3: compare
    for dn, prediction, ticker in snapshots:
        evt = ticker.rsplit("-", 1)[0]
        sv = settlements.get(evt, {}).get(ticker)
        stats = by_date_stats[dn]
        if prediction == "YES":
            stats["locked_yes_total"] += 1
            if sv == 10000:
                stats["locked_yes_correct"] += 1
            elif sv == 0:
                stats["locked_yes_wrong"] += 1
            else:
                stats["locked_yes_pending"] += 1
        else:  # NO
            stats["locked_no_total"] += 1
            if sv == 0:
                stats["locked_no_correct"] += 1
            elif sv == 10000:
                stats["locked_no_wrong"] += 1
            else:
                stats["locked_no_pending"] += 1

    print()
    print(f"{'DATE':<12} | {'YES total':>9} | {'YES_correct':>11} | {'YES_wrong':>9} | {'NO total':>9} | {'NO_correct':>10} | {'NO_wrong':>8}")
    print("-" * 100)
    g_yt = g_yc = g_yw = g_nt = g_nc = g_nw = 0
    for dn in sorted(by_date_stats.keys()):
        s = by_date_stats[dn]
        print(f"{dn:<12} | {s['locked_yes_total']:>9} | {s['locked_yes_correct']:>11} | {s['locked_yes_wrong']:>9} | {s['locked_no_total']:>9} | {s['locked_no_correct']:>10} | {s['locked_no_wrong']:>8}")
        g_yt += s["locked_yes_total"]; g_yc += s["locked_yes_correct"]; g_yw += s["locked_yes_wrong"]
        g_nt += s["locked_no_total"]; g_nc += s["locked_no_correct"]; g_nw += s["locked_no_wrong"]

    print("-" * 100)
    print(f"{'TOTAL':<12} | {g_yt:>9} | {g_yc:>11} | {g_yw:>9} | {g_nt:>9} | {g_nc:>10} | {g_nw:>8}")
    print()
    if g_yt > 0:
        yes_settled = g_yc + g_yw  # exclude pending
        yes_acc = (g_yc / yes_settled * 100) if yes_settled else 0
        print(f"Locked-YES accuracy: {g_yc}/{yes_settled} = {yes_acc:.1f}%  (wrong: {g_yw})")
    if g_nt > 0:
        no_settled = g_nc + g_nw
        no_acc = (g_nc / no_settled * 100) if no_settled else 0
        print(f"Locked-NO accuracy:  {g_nc}/{no_settled} = {no_acc:.1f}%  (wrong: {g_nw})")
    print()
    if g_yw > 0:
        print(f"⚠ {g_yw} false-positive locked-YES — these would have cost us in arb deployments")
    else:
        print("✅ Zero false-positive locked-YES predictions across historical data")


if __name__ == "__main__":
    main()
