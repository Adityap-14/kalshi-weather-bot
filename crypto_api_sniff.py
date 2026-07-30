"""Sniff the Pavlov Lab crypto scanner's backend API. Non-headless; user opens the
CRYPTO tab and clicks 'Scan BTC Markets'. Logs every non-static network request +
JSON response so we can find the scanner's data endpoint. READ-ONLY."""
import json, time
from pathlib import Path
from playwright.sync_api import sync_playwright

PROFILE_DIR = Path(r"C:\Reports\playwright-profile-pavlov")
URL = "https://purplesalmon.xyz/pavlov-lab"
OUT = Path(r"C:\Reports\PurpleSalmon\crypto-api-sniff.jsonl")
SKIP = (".js", ".css", ".png", ".jpg", ".svg", ".woff", ".ico", "fonts.g", "analytics",
        "gtag", "sentry", ".webp", "hot-update")
hits = []

with sync_playwright() as pw:
    ctx = pw.chromium.launch_persistent_context(
        user_data_dir=str(PROFILE_DIR), headless=False,
        viewport={"width": 1400, "height": 1600},
        args=["--disable-blink-features=AutomationControlled"],
        ignore_default_args=["--enable-automation"])
    page = ctx.pages[0] if ctx.pages else ctx.new_page()

    def on_response(resp):
        try:
            u = resp.url
            if any(s in u.lower() for s in SKIP):
                return
            ct = (resp.headers or {}).get("content-type", "")
            if "json" not in ct and "text" not in ct:
                return
            body = ""
            try:
                body = resp.text()[:4000]
            except Exception:
                pass
            # keep anything that looks like scanner/market data
            low = (u + body).lower()
            if any(k in low for k in ("btc", "crypto", "scan", "kalshi", "prob", "signal",
                                      "up", "down", "contract", "edge", "market")):
                rec = {"url": u, "status": resp.status, "ct": ct, "body": body}
                hits.append(rec)
                print(f"  HIT {resp.status} {u[:90]}", flush=True)
        except Exception:
            pass

    page.on("response", on_response)
    page.goto(URL, wait_until="domcontentloaded")
    print(">>> BROWSER OPEN. Open the CRYPTO tab and click 'Scan BTC Markets'. Logging 120s...", flush=True)
    for i in range(24):
        time.sleep(5)
        print(f"  [{i*5}s] captured {len(hits)} candidate API calls", flush=True)

    with OUT.open("w", encoding="utf-8") as f:
        for h in hits:
            f.write(json.dumps(h, ensure_ascii=False) + "\n")
    print(f">>> wrote {len(hits)} API calls -> {OUT}", flush=True)
    ctx.close()
