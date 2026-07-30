import datetime as dt
import pavlov_agent_scraper as pscr
checks = [
    ("KXHIGHLAX", "KXHIGHLAX-26JUN16-B69.5"),
    ("KXHIGHTHOU", "KXHIGHTHOU-26JUN16-B83.5"),
    ("KXHIGHTDC", "KXHIGHTDC-26JUN16-B78.5"),
    ("KXHIGHTPHX", "KXHIGHTPHX-26JUN16-B109.5"),
    ("KXHIGHCHI", "KXHIGHCHI-26JUN16-B75.5"),
    ("KXHIGHTSEA", "KXHIGHTSEA-26JUN16-B78.5"),
]
for ser, tk in checks:
    try:
        mkts = pscr._live_event_markets(ser, dt.date(2026, 6, 16))
        m = next((x for x in mkts if x.get("ticker") == tk), None)
        if m:
            print(f"{tk:<28} status={m.get('status')} result={m.get('result')}")
        else:
            print(f"{tk:<28} not found in event list")
    except Exception as e:
        print(tk, "err", e)
