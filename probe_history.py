"""probe_history.py — read-only: open a past day in POSITIONS history and dump it."""
import sys
from pathlib import Path
from playwright.sync_api import sync_playwright

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

URL = "https://purplesalmon.xyz/pavlov-lab"
PROFILE_DIR = Path(r"C:\Reports\playwright-profile-pavlov")
SHOT = Path(r"C:\Reports\pavlov-debug")


def main() -> int:
    SHOT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE_DIR), headless=True,
            viewport={"width": 1400, "height": 1800},
            args=["--disable-blink-features=AutomationControlled"],
            ignore_default_args=["--enable-automation"],
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(URL, wait_until="domcontentloaded")
        page.wait_for_timeout(3500)
        try:
            page.wait_for_load_state("networkidle", timeout=10000)
        except Exception:
            pass

        # day list is on the default landing view; do NOT click POSITIONS.
        # find day buttons
        btns = page.get_by_role("button")
        day_btns = []
        for i in range(min(btns.count(), 60)):
            try:
                t = btns.nth(i).inner_text(timeout=400).strip().replace("\n", " ")
            except Exception:
                continue
            if t and any(mon in t for mon in
                         ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug")) and "win" in t.lower():
                day_btns.append((i, t))
        print(f"[history] {len(day_btns)} day buttons")
        for i, t in day_btns[:5]:
            print(f"   [{i}] {t}")

        if day_btns:
            idx, label = day_btns[0]
            print(f"\n[click] opening day: {label}")
            try:
                btns.nth(idx).click(timeout=6000)
                page.wait_for_timeout(3000)
            except Exception as e:
                print(f"[warn] day click: {e}")
            body = page.locator("body").inner_text()
            (SHOT / "history-day-body.txt").write_text(body, encoding="utf-8")
            page.screenshot(path=str(SHOT / "history-day.png"), full_page=True)
            print(f"[dump] body {len(body)} chars -> history-day-body.txt")
            # print a slice that likely holds the positions
            print("\n----- BODY (first 2500 chars) -----")
            print(body[:2500])
        ctx.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
