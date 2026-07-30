"""
probe_agent.py — read-only diagnostic for the Pavlov "Agent" tab.

Discovers the current UI: login state, tab/button labels, and whether the
V13 scan report renders on the Agent tab. Writes a screenshot + prints a
structured dump. No clicking of trade/order controls.
"""

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

URL = "https://purplesalmon.xyz/pavlov-lab"
PROFILE_DIR = Path(r"C:\Reports\playwright-profile-pavlov")
SHOT_DIR = Path(r"C:\Reports\pavlov-debug")

LOGIN_MARKERS = ["Sign in", "Sign In", "Log in", "Log In", "Continue with", "Connect Wallet"]
SCAN_MARKERS = ["V13 PROTOCOL", "MARKET CATALOG", "PROTOCOL ANALYSIS", "MACRO OVERVIEW",
                "SCAN", "Scan", "RUN AGENT", "Run Agent", "GENERATE", "AGENT"]


def labels(loc):
    out = []
    try:
        for i in range(min(loc.count(), 40)):
            try:
                t = loc.nth(i).inner_text(timeout=500).strip().replace("\n", " ")
                if t:
                    out.append(t[:60])
            except Exception:
                pass
    except Exception:
        pass
    return out


def main() -> int:
    SHOT_DIR.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE_DIR),
            headless=True,
            viewport={"width": 1400, "height": 1600},
            user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/131.0.0.0 Safari/537.36"),
            args=["--disable-blink-features=AutomationControlled"],
            ignore_default_args=["--enable-automation"],
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(URL, wait_until="domcontentloaded")
        page.wait_for_timeout(4000)
        try:
            page.wait_for_load_state("networkidle", timeout=12000)
        except Exception:
            pass

        body = page.locator("body").inner_text()
        print(f"[url] {page.url}")
        print(f"[title] {page.title()}")
        print(f"[body_chars] {len(body)}")

        logged_out = [m for m in LOGIN_MARKERS if m in body]
        print(f"[login_markers_present] {logged_out or 'none (likely logged IN)'}")

        print("\n[buttons]")
        for t in labels(page.get_by_role("button")):
            print(f"   • {t}")
        print("\n[tabs]")
        for t in labels(page.get_by_role("tab")):
            print(f"   • {t}")
        print("\n[links]")
        for t in labels(page.get_by_role("link"))[:25]:
            print(f"   • {t}")

        print("\n[scan_markers_in_body]")
        for m in SCAN_MARKERS:
            if m in body:
                print(f"   ✓ {m}")

        page.screenshot(path=str(SHOT_DIR / "agent-probe-01-landing.png"), full_page=True)

        # Try to reach the Agent tab.
        for sel_name, fn in [
            ("button PAVLOV AGENT", lambda: page.get_by_role("button", name="PAVLOV AGENT")),
            ("text PAVLOV AGENT", lambda: page.get_by_text("PAVLOV AGENT", exact=True)),
            ("text Pavlov Agent", lambda: page.get_by_text("Pavlov Agent", exact=False)),
        ]:
            try:
                loc = fn()
                cnt = loc.count()
                print(f"\n[agent-tab probe] {sel_name}: count={cnt}")
                if cnt:
                    loc.first.click(timeout=4000)
                    page.wait_for_timeout(3500)
                    print(f"   clicked via {sel_name}; url now {page.url}")
                    break
            except Exception as e:
                print(f"[agent-tab probe] {sel_name}: ERR {str(e)[:80]}")

        page.wait_for_timeout(2000)
        body2 = page.locator("body").inner_text()
        print(f"\n[after-agent body_chars] {len(body2)}")
        print("[after-agent buttons]")
        for t in labels(page.get_by_role("button")):
            print(f"   • {t}")
        print("[after-agent scan_markers]")
        for m in SCAN_MARKERS:
            if m in body2:
                print(f"   ✓ {m}")
        page.screenshot(path=str(SHOT_DIR / "agent-probe-02-agent-tab.png"), full_page=True)

        # Save raw text dump for inspection.
        (SHOT_DIR / "agent-probe-body.txt").write_text(body2, encoding="utf-8")
        print(f"\n[done] screenshots + body dump in {SHOT_DIR}")
        ctx.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
