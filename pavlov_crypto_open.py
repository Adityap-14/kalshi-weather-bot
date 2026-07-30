"""Open Pavlov Lab NON-headless so the user clicks into the CRYPTO tab; poll for
crypto content and capture it. READ-ONLY. Reuses the logged-in profile."""
import time, re
from pathlib import Path
from playwright.sync_api import sync_playwright

PROFILE_DIR = Path(r"C:\Reports\playwright-profile-pavlov")
URL = "https://purplesalmon.xyz/pavlov-lab"
OUT = Path(r"C:\Reports\PurpleSalmon\pavlov-crypto-capture.txt")

def is_crypto(body):
    # real crypto PICK markers — NOT the "Crypto" category label on the archive
    if "Bitcoin" in body or "Ethereum" in body or "Solana" in body:
        return True
    if re.search(r"\b(BTC|ETH|SOL|XRP)\b", body) and re.search(r"\$?\d{2,3},?\d{3}", body):
        return True   # ticker + a crypto-scale price like 60,000 / $104,250
    return False

with sync_playwright() as pw:
    ctx = pw.chromium.launch_persistent_context(
        user_data_dir=str(PROFILE_DIR), headless=False,
        viewport={"width": 1400, "height": 1600},
        args=["--disable-blink-features=AutomationControlled"],
        ignore_default_args=["--enable-automation"])
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    page.goto(URL, wait_until="domcontentloaded")
    page.wait_for_timeout(2500)
    print(">>> BROWSER OPEN. Click the CRYPTO tab now (and into the picks). Watching 140s...", flush=True)

    best = ""
    captured = False
    for i in range(35):                       # ~140s of polling
        time.sleep(4)
        try:
            body = page.locator("body").inner_text()
        except Exception:
            continue
        if is_crypto(body):
            time.sleep(3)                     # let the rest render
            try:
                body = page.locator("body").inner_text()
            except Exception:
                pass
            best = body
            captured = True
            print(f"  [{i*4}s] CRYPTO PICKS detected ({len(body)} chars) — captured", flush=True)
            break
        if len(body) > len(best):
            best = body
        print(f"  [{i*4}s] url={page.url} len={len(body)} (waiting for you to open CRYPTO)", flush=True)

    OUT.write_text(best, encoding="utf-8")
    print(f">>> {'CRYPTO captured' if captured else 'no crypto detected — saved last view'}: "
          f"{len(best)} chars -> {OUT}", flush=True)
    ctx.close()
