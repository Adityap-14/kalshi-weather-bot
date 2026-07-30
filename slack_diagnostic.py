"""
slack_diagnostic.py

One-shot: opens the channel headed and prints DOM facts so we can fix selectors.
Pause for 5s so you can scroll the channel manually if you want, then dumps stats.
"""

import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

CHANNEL_URL = "https://app.slack.com/client/T0AEPB6R4G7/C0AF4QEARGA"
PROFILE_DIR = Path(r"C:\Reports\playwright-profile-slack")

PROBE_JS = """() => {
    const sel = (s) => document.querySelectorAll(s).length;
    const first = (s) => {
        const el = document.querySelector(s);
        return el ? (el.textContent || '').slice(0, 100).trim() : null;
    };
    return {
        url: location.href,
        title: document.title,
        bodyChars: document.body.innerText.length,
        maxwellMentions: (document.body.innerText.match(/Maxwell/g) || []).length,
        pdfMentions: (document.body.innerText.match(/\\.pdf/gi) || []).length,
        counts: {
            'data-qa=message_container': sel('[data-qa="message_container"]'),
            'data-qa-id=message_container': sel('[data-qa-id="message_container"]'),
            '.c-message_kit__message': sel('.c-message_kit__message'),
            '.c-message_kit__background': sel('.c-message_kit__background'),
            '.c-virtual_list__item': sel('.c-virtual_list__item'),
            '[role=listitem]': sel('[role="listitem"]'),
            'a[href*=files.slack.com]': sel('a[href*="files.slack.com"]'),
            'a[href*=.pdf]': sel('a[href*=".pdf"]'),
            '[data-qa=file_name]': sel('[data-qa="file_name"]'),
            '[data-qa=message_sender_name]': sel('[data-qa="message_sender_name"]'),
            '.c-message__sender': sel('.c-message__sender'),
            '[aria-label*=Maxwell]': sel('[aria-label*="Maxwell"]'),
        },
        firstSender: first('[data-qa="message_sender_name"], .c-message__sender'),
        firstMsgKitText: first('.c-message_kit__message, .c-message_kit__background'),
    };
}"""


def main() -> int:
    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE_DIR),
            headless=False,
            viewport={"width": 1400, "height": 900},
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
            args=["--disable-blink-features=AutomationControlled"],
            ignore_default_args=["--enable-automation"],
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(CHANNEL_URL, wait_until="domcontentloaded")
        page.wait_for_timeout(5_000)

        print("\n=== INITIAL STATE ===")
        print(json.dumps(page.evaluate(PROBE_JS), indent=2))

        print("\n>>> You have 10 seconds to scroll up in the Slack window if you want, then I'll re-probe.")
        time.sleep(10)

        print("\n=== AFTER YOUR SCROLL ===")
        print(json.dumps(page.evaluate(PROBE_JS), indent=2))

        ctx.close()
        return 0


if __name__ == "__main__":
    sys.exit(main())
