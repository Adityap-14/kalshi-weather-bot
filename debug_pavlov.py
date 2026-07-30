"""
debug_pavlov.py

Headed Pavlov diagnostic. Walks through each step and screenshots/logs what
it finds. Run this once and paste the output + look at the screenshots.

Output:
  C:\\Reports\\pavlov-debug\\01-landed.png      after page load
  C:\\Reports\\pavlov-debug\\02-positions.png   after clicking POSITIONS
  C:\\Reports\\pavlov-debug\\03-pre-scan.png    just before clicking SCAN
  C:\\Reports\\pavlov-debug\\04-post-scan.png   after the 30s wait
  Console: status of each selector, found/not found, click success/fail.
"""

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

PROFILE_DIR = Path(r"C:\Reports\playwright-profile-pavlov")
SCREENSHOT_DIR = Path(r"C:\Reports\pavlov-debug")
URL = "https://purplesalmon.xyz/pavlov-lab"


def main() -> int:
    SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE_DIR),
            headless=False,
            viewport={"width": 1400, "height": 900},
            args=["--disable-blink-features=AutomationControlled"],
            ignore_default_args=["--enable-automation"],
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(URL, wait_until="domcontentloaded")
        page.wait_for_timeout(4_000)
        page.screenshot(path=str(SCREENSHOT_DIR / "01-landed.png"))
        print(f"[step 1] page URL: {page.url}")
        print(f"[step 1] title: {page.title()}")
        print(f"[step 1] body chars: {len(page.locator('body').inner_text())}")

        # Probe selectors
        for name, sel in [
            ("POSITIONS button (role)", lambda: page.get_by_role("button", name="POSITIONS")),
            ("POSITIONS text", lambda: page.get_by_text("POSITIONS", exact=True)),
            ("SCAN button (role)", lambda: page.get_by_role("button", name="SCAN LIVE WEATHER")),
            ("SCAN text", lambda: page.get_by_text("SCAN LIVE WEATHER", exact=False)),
        ]:
            try:
                loc = sel()
                count = loc.count()
                print(f"  [probe] {name}: count={count}")
            except Exception as e:
                print(f"  [probe] {name}: ERROR {e}")

        # Click POSITIONS
        print("[step 2] clicking POSITIONS...")
        try:
            page.get_by_role("button", name="POSITIONS").first.click(timeout=5_000)
            print("  → click succeeded")
        except Exception as e:
            print(f"  → click failed: {e}")
        page.wait_for_timeout(2_000)
        page.screenshot(path=str(SCREENSHOT_DIR / "02-positions.png"))

        # Pre-scan probe
        body = page.locator("body").inner_text()
        signals_line = next((l for l in body.split("\n") if "REC" in l and "WATCH" in l), "(no Signals line found)")
        print(f"[step 3] Signals line pre-scan: {signals_line.strip()}")
        page.screenshot(path=str(SCREENSHOT_DIR / "03-pre-scan.png"))

        # Click SCAN LIVE WEATHER
        print("[step 4] clicking SCAN LIVE WEATHER...")
        try:
            btn = page.get_by_role("button", name="SCAN LIVE WEATHER").first
            print(f"  scan button visible: {btn.is_visible()}")
            print(f"  scan button enabled: {btn.is_enabled()}")
            btn.click(timeout=10_000)
            print("  → click succeeded")
        except Exception as e:
            print(f"  → click failed: {e}")

        # Wait and check progressively
        for sec in (5, 15, 30, 45):
            page.wait_for_timeout((sec - (sec - 5 if sec == 5 else (sec - 15 if sec == 15 else (sec - 30 if sec == 30 else 15)))) * 1000)
            body = page.locator("body").inner_text()
            signals = next((l for l in body.split("\n") if "REC" in l and "WATCH" in l), "(none)")
            print(f"  +{sec}s: Signals = {signals.strip()}")

        page.screenshot(path=str(SCREENSHOT_DIR / "04-post-scan.png"))
        print(f"\n[done] screenshots in {SCREENSHOT_DIR}")
        ctx.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
