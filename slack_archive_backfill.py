"""
slack_archive_backfill.py

Walks #purple-salmon-weather from newest to oldest in tiny 200px scroll steps,
catching every PDF Maxwell posted. Stops after TARGET_COUNT unique PDFs.

Idempotent: skips PDFs whose target file already exists. Safe to re-run.
"""

import re
import sys
from datetime import date, datetime
from pathlib import Path

from playwright.sync_api import sync_playwright

CHANNEL_URL = "https://app.slack.com/client/T0AEPB6R4G7/C0AF4QEARGA"
REPORTS_ROOT = Path(r"C:\Reports\PurpleSalmon")
PROFILE_DIR = Path(r"C:\Reports\playwright-profile-slack")
SENDER_NAME = "Maxwell Wojcik"
HEADLESS = False

TARGET_COUNT = 10
SCROLL_PX = 250         # small step so no message is skipped
PAUSE_MS = 1_800        # let Slack hydrate file previews fully
MAX_STEPS = 2000
STAGNATION_LIMIT = 30


def build_filename(file_title: str, msg_date: date) -> str:
    iso = msg_date.isoformat()
    m = re.search(r"#\s*(\d+)", file_title or "")
    if m:
        return f"{iso}_Purple Salmon Report Issue #{m.group(1)}.pdf"
    return f"{iso}_Purple Salmon Report.pdf"


def parse_label_date(label: str) -> date | None:
    if not label:
        return None
    today = date.today()
    if label.startswith("Today"):
        return today
    if label.startswith("Yesterday"):
        return date.fromordinal(today.toordinal() - 1)
    m = re.match(
        r"(?P<mon>[A-Za-z]+)\s+(?P<day>\d+)(?:st|nd|rd|th)?(?:,\s*(?P<year>\d{4}))?",
        label,
    )
    if not m:
        return None
    months = {
        "Jan": 1, "Feb": 2, "Mar": 3, "Apr": 4, "May": 5, "Jun": 6,
        "Jul": 7, "Aug": 8, "Sep": 9, "Oct": 10, "Nov": 11, "Dec": 12,
    }
    mon = months.get(m.group("mon")[:3])
    if not mon:
        return None
    year = int(m.group("year")) if m.group("year") else today.year
    try:
        return date(year, mon, int(m.group("day")))
    except Exception:
        return None


def extract_message_date(msg) -> date | None:
    ts_locator = msg.locator(
        '[data-ts], a.c-timestamp, [data-qa="message_timestamp_label"]'
    ).first
    if ts_locator.count() == 0:
        return None
    ts_raw = ts_locator.get_attribute("data-ts")
    if ts_raw:
        try:
            return datetime.fromtimestamp(float(ts_raw)).date()
        except Exception:
            pass
    label = ts_locator.get_attribute("aria-label") or ""
    return parse_label_date(label)


def collect_pdfs(page) -> list[dict]:
    out = []
    messages = page.locator('[data-qa="message_container"]')
    n = messages.count()
    for i in range(n):
        msg = messages.nth(i)
        sender_el = msg.locator('[data-qa="message_sender_name"]').first
        sender = (
            sender_el.inner_text(timeout=1_500).strip() if sender_el.count() else ""
        )
        if SENDER_NAME.lower() not in sender.lower():
            continue
        links = msg.locator('a[href*=".pdf"]').all()
        seen_hrefs = set()
        for link in links:
            href = link.get_attribute("href") or ""
            if ".pdf" not in href.lower() or href in seen_hrefs:
                continue
            seen_hrefs.add(href)
            title_el = msg.locator('[data-qa="file_name"]').first
            title = (
                title_el.inner_text(timeout=1_500).strip() if title_el.count() else ""
            )
            out.append({
                "href": href,
                "title": title,
                "date": extract_message_date(msg),
            })
    return out


SCROLL_BY_JS = """(dy) => {
    const start = document.querySelector('[data-qa="message_container"]');
    if (!start) return false;
    let el = start;
    while (el && el !== document.body) {
        const s = getComputedStyle(el);
        if ((s.overflowY === 'auto' || s.overflowY === 'scroll')
            && el.scrollHeight > el.clientHeight) {
            el.scrollBy(0, dy);
            return el.scrollTop;
        }
        el = el.parentElement;
    }
    return false;
}"""

ANCHOR_BOTTOM_JS = """() => {
    const start = document.querySelector('[data-qa="message_container"]');
    if (!start) return false;
    let el = start;
    while (el && el !== document.body) {
        const s = getComputedStyle(el);
        if ((s.overflowY === 'auto' || s.overflowY === 'scroll')
            && el.scrollHeight > el.clientHeight) {
            el.scrollTop = el.scrollHeight;
            return true;
        }
        el = el.parentElement;
    }
    return false;
}"""


def main() -> int:
    REPORTS_ROOT.mkdir(parents=True, exist_ok=True)
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE_DIR),
            headless=HEADLESS,
            accept_downloads=True,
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
        try:
            page.wait_for_selector('[data-qa="message_container"]', timeout=45_000)
        except Exception:
            print("[error] Message list never loaded.")
            ctx.close()
            return 2

        # Slack renders messages lazily — wait until at least 10 are in the DOM.
        # If that never happens, wake up the virtual list with a small wheel scroll.
        page.wait_for_timeout(2_000)
        msg_pane = page.locator(
            '[data-qa="message_pane"], .p-message_pane, .p-workspace__primary_view'
        ).first
        if msg_pane.count():
            box = msg_pane.bounding_box()
            if box:
                page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        else:
            page.mouse.move(700, 500)

        for _ in range(20):
            n = page.locator('[data-qa="message_container"]').count()
            if n >= 10:
                break
            page.mouse.wheel(0, 200)   # nudge down then up to wake virtual list
            page.wait_for_timeout(400)
            page.mouse.wheel(0, -200)
            page.wait_for_timeout(600)
        print(f"[ready] {page.locator('[data-qa=\"message_container\"]').count()} messages visible after warm-up")

        page.evaluate(ANCHOR_BOTTOM_JS)
        page.wait_for_timeout(1_500)

        all_pdfs: dict[str, dict] = {}
        stagnation = 0
        last_message_count = 0

        for step in range(MAX_STEPS):
            for entry in collect_pdfs(page):
                all_pdfs.setdefault(entry["href"], entry)

            if len(all_pdfs) >= TARGET_COUNT:
                nums = sorted(
                    (int(re.search(r"#\s*(\d+)", e["title"] or "").group(1))
                     for e in all_pdfs.values()
                     if re.search(r"#\s*(\d+)", e["title"] or "")),
                    reverse=True,
                )
                print(f"[done] {len(all_pdfs)} PDFs. Top issues: {nums[:TARGET_COUNT]}")
                break

            # Real mouse wheel scroll up over the message area
            page.mouse.wheel(0, -SCROLL_PX * 3)
            page.wait_for_timeout(PAUSE_MS)

            current_msgs = page.locator('[data-qa="message_container"]').count()
            if current_msgs <= last_message_count:
                stagnation += 1
            else:
                stagnation = 0
            last_message_count = current_msgs

            if step % 5 == 0:
                nums = sorted(
                    (int(re.search(r"#\s*(\d+)", e["title"] or "").group(1))
                     for e in all_pdfs.values()
                     if re.search(r"#\s*(\d+)", e["title"] or "")),
                    reverse=True,
                )
                print(
                    f"[step {step:4d}] msgs={current_msgs:3d} pdfs={len(all_pdfs):3d} "
                    f"top={nums[:10]} stag={stagnation}"
                )

            if stagnation >= STAGNATION_LIMIT:
                print(f"[stop] No new messages loading after {stagnation} steps.")
                break

        print(f"\n[summary] {len(all_pdfs)} unique PDF(s). Downloading...")
        saved = skipped = failed = 0
        for entry in all_pdfs.values():
            msg_date = entry["date"] or date.today()
            target_dir = REPORTS_ROOT / msg_date.isoformat()
            target_dir.mkdir(parents=True, exist_ok=True)
            filename = build_filename(entry["title"], msg_date)
            out_path = target_dir / filename
            if out_path.exists():
                skipped += 1
                continue
            try:
                resp = ctx.request.get(entry["href"])
                if resp.status != 200:
                    print(f"[fail] HTTP {resp.status} for {filename}")
                    failed += 1
                    continue
                out_path.write_bytes(resp.body())
                print(f"[save] {out_path}")
                saved += 1
            except Exception as e:
                print(f"[fail] {filename}: {e}")
                failed += 1

        print(f"\n[final] saved={saved} skipped={skipped} failed={failed}")
        ctx.close()
        return 0


if __name__ == "__main__":
    sys.exit(main())
