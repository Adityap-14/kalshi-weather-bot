"""Open Kalshi headed, log all XHR, so we can see where prices actually come from."""

import json
import sys
from pathlib import Path
from playwright.sync_api import sync_playwright

PROFILE_DIR = Path(r"C:\Reports\playwright-profile-kalshi")
URLS = [
    "https://kalshi.com/markets/kxhighchi",
    "https://kalshi.com/events/KXHIGHCHI-26MAY15",
    "https://kalshi.com/markets/kxhighchi/highest-temperature-in-chicago",
    "https://kalshi.com",  # baseline
]


def main() -> int:
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    seen_xhr: list[dict] = []

    def handler(r):
        # Only API-like responses
        url = r.url
        if r.request.resource_type not in ("xhr", "fetch"):
            return
        seen_xhr.append({
            "url": url[:160],
            "status": r.status,
            "method": r.request.method,
        })

    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE_DIR),
            headless=True,
            viewport={"width": 1400, "height": 900},
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.on("response", handler)

        for url in URLS:
            seen_xhr.clear()
            print(f"\n>>> {url}")
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=20_000)
                page.wait_for_timeout(4_000)
                print(f"  final URL: {page.url}")
                print(f"  page title: {page.title()[:80]}")
                # Show distinct host+path prefixes seen
                seen_hosts = {}
                for x in seen_xhr:
                    key = x["url"].split("?")[0][:80]
                    seen_hosts[key] = seen_hosts.get(key, 0) + 1
                print(f"  {len(seen_xhr)} XHR/fetch reqs, distinct paths:")
                for k, v in sorted(seen_hosts.items(), key=lambda x: -x[1])[:15]:
                    print(f"    {v:>3}x  {k}")
            except Exception as e:
                print(f"  ERROR: {e}")

        ctx.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
