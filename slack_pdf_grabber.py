"""
slack_pdf_grabber.py

Polls Slack web for new content from Maxwell Wojcik in #purple-salmon-weather.
Each run: downloads today's PDF if not yet saved, and appends any new text
messages from Maxwell to a per-day message log.

First run: keep HEADLESS = False. If the browser opens to a logged-out page,
sign in manually -- cookies persist in PROFILE_DIR for subsequent runs.
Once a real run succeeds, flip HEADLESS = True.
"""

import hashlib
import json
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import sync_playwright


def preview_to_download_url(preview_url: str) -> str | None:
    """Convert a Slack preview URL (returns HTML) into the direct file download URL.

    Preview:  https://workspace.slack.com/files/U_USER/F_FILE/name.pdf?origin_team=T_TEAM&...
    Download: https://files.slack.com/files-pri/T_TEAM-F_FILE/download/name.pdf
    """
    try:
        parsed = urlparse(preview_url)
        parts = parsed.path.strip("/").split("/")
        if len(parts) < 4 or parts[0] != "files":
            return None
        file_id = parts[2]
        filename = parts[3]
        team_id = (parse_qs(parsed.query).get("origin_team") or [None])[0]
        if not team_id:
            return None
        return f"https://files.slack.com/files-pri/{team_id}-{file_id}/download/{filename}"
    except Exception:
        return None

CHANNEL_URL = "https://app.slack.com/client/T0AEPB6R4G7/C0AF4QEARGA"
REPORTS_ROOT = Path(r"C:\Reports\PurpleSalmon")
PROFILE_DIR = Path(r"C:\Reports\playwright-profile-slack")
STATE_FILE = REPORTS_ROOT / ".slack-state.json"
SENDER_NAME = "Maxwell Wojcik"
HEADLESS = True


def today_dir() -> Path:
    return REPORTS_ROOT / date.today().isoformat()


def latest_issue_number_on_disk() -> int | None:
    """Scan ALL date folders for the highest issue number we have. We must
    look across the whole archive, not just today — otherwise on a fresh
    morning we'd happily re-download yesterday's PDF into today's folder."""
    if not REPORTS_ROOT.exists():
        return None
    best = None
    for folder in REPORTS_ROOT.iterdir():
        if not folder.is_dir():
            continue
        for p in folder.glob("*Issue*.pdf"):
            m = re.search(r"#\s*(\d+)", p.name)
            if m:
                n = int(m.group(1))
                if best is None or n > best:
                    best = n
    return best


def today_already_grabbed_issue(slack_issue_num: int | None) -> bool:
    """True only if we already have the latest available issue (or higher).
    If a NEWER issue exists in Slack than on disk, we re-grab."""
    on_disk = latest_issue_number_on_disk()
    if on_disk is None:
        return False
    if slack_issue_num is None:
        # Couldn't parse Slack's latest — fall back to "any PDF for today"
        return True
    return on_disk >= slack_issue_num


def load_seen() -> set[str]:
    if not STATE_FILE.exists():
        return set()
    try:
        return set(json.loads(STATE_FILE.read_text(encoding="utf-8")).get("seen", []))
    except Exception:
        return set()


def save_seen(seen: set[str]) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(
        json.dumps({"seen": sorted(seen)}, indent=2), encoding="utf-8"
    )


def msg_hash(timestamp: str, body: str) -> str:
    return hashlib.sha1(f"{timestamp}|{body}".encode("utf-8")).hexdigest()[:16]


def slack_label_date(label: str, today: date | None = None) -> date | None:
    """Best-effort parse of Slack's visible timestamp label."""
    today = today or date.today()
    text = (label or "").strip().lower()
    if not text:
        return None
    if text.startswith("today"):
        return today
    if text.startswith("yesterday"):
        return today - timedelta(days=1)
    if re.match(r"^\d{1,2}:\d{2}\s*(am|pm)?$", text):
        return today

    m = re.search(
        r"\b(january|february|march|april|may|june|july|august|september|october|november|december|"
        r"jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec)\s+"
        r"(\d{1,2})(?:st|nd|rd|th)?(?:,\s*(\d{4}))?",
        text,
    )
    if not m:
        return None
    month_names = {
        "jan": 1, "january": 1, "feb": 2, "february": 2,
        "mar": 3, "march": 3, "apr": 4, "april": 4,
        "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
        "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
        "oct": 10, "october": 10, "nov": 11, "november": 11,
        "dec": 12, "december": 12,
    }
    year = int(m.group(3)) if m.group(3) else today.year
    try:
        parsed = date(year, month_names[m.group(1)], int(m.group(2)))
    except Exception:
        return None
    if parsed > today + timedelta(days=31) and not m.group(3):
        parsed = date(year - 1, parsed.month, parsed.day)
    return parsed


def find_latest_pdf(page) -> tuple[str | None, str | None]:
    """Return (pdf_url, file_title) for the most recent PDF posted by SENDER_NAME."""
    messages = page.locator('[data-qa="message_container"]')
    n = messages.count()
    for i in range(n - 1, -1, -1):
        msg = messages.nth(i)
        sender_el = msg.locator('[data-qa="message_sender_name"]').first
        sender_text = (
            sender_el.inner_text(timeout=2_000).strip() if sender_el.count() else ""
        )
        if SENDER_NAME.lower() not in sender_text.lower():
            continue

        # Collect every link in the message that mentions a PDF, then rank
        # them so that direct-download URLs win over Slack preview pages.
        all_links = msg.locator('a[href*=".pdf"], a[href*="/files-pri/"], a[href*="/download/"]').all()
        scored: list[tuple[int, str]] = []
        for link in all_links:
            href = link.get_attribute("href") or ""
            if not href:
                continue
            score = 0
            if "/download/" in href:
                score += 10
            if "files.slack.com/files-pri/" in href:
                score += 5
            if href.lower().endswith(".pdf"):
                score += 3
            if "/files/" in href and ".pdf" in href.lower():
                score += 1
            if score > 0:
                scored.append((score, href))
        if not scored:
            continue
        scored.sort(reverse=True)
        title_el = msg.locator('[data-qa="file_name"]').first
        title = title_el.inner_text(timeout=2_000).strip() if title_el.count() else ""
        return scored[0][1], title
    return None, None


def build_filename(file_title: str) -> str:
    today = date.today().isoformat()
    issue = ""
    if file_title:
        m = re.search(r"#\s*(\d+)", file_title)
        if m:
            issue = f"Issue #{m.group(1)}"
    if issue:
        return f"{today}_Purple Salmon Report {issue}.pdf"
    return f"{today}_Purple Salmon Report.pdf"


def scrape_messages(page) -> int:
    """Capture any new text messages from SENDER_NAME, append to today's log."""
    seen = load_seen()
    new_entries: list[tuple[str, str]] = []
    skipped_old = 0

    messages = page.locator('[data-qa="message_container"]')
    n = messages.count()
    for i in range(n):
        msg = messages.nth(i)
        sender_el = msg.locator('[data-qa="message_sender_name"]').first
        sender_text = (
            sender_el.inner_text(timeout=2_000).strip() if sender_el.count() else ""
        )
        if SENDER_NAME.lower() not in sender_text.lower():
            continue

        ts_el = msg.locator(
            'a.c-timestamp, [data-qa="message_timestamp_label"], a.c-link--timestamp'
        ).first
        ts_str = ""
        if ts_el.count():
            ts_str = (
                ts_el.get_attribute("aria-label")
                or ts_el.inner_text(timeout=1_000)
                or ""
            ).strip()

        body_el = msg.locator(
            '[data-qa="message-text"], [data-qa="message_content"]'
        ).first
        body_text = (
            body_el.inner_text(timeout=2_000).strip() if body_el.count() else ""
        )
        if not body_text:
            continue

        h = msg_hash(ts_str, body_text)
        if h in seen:
            continue
        msg_date = slack_label_date(ts_str)
        if msg_date != date.today():
            if msg_date is not None:
                seen.add(h)
            skipped_old += 1
            continue
        new_entries.append((ts_str, body_text))
        seen.add(h)

    if new_entries:
        today_dir().mkdir(parents=True, exist_ok=True)
        log_path = today_dir() / "slack-messages.txt"
        captured_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with log_path.open("a", encoding="utf-8") as f:
            for ts, body in new_entries:
                ts_label = ts if ts else "unknown time"
                f.write(f"\n[{ts_label}] (captured {captured_at})\n{body}\n")
        save_seen(seen)
        print(f"[ok] Captured {len(new_entries)} new message(s) to {log_path}")
    else:
        print("[info] No new messages.")
        if skipped_old:
            save_seen(seen)
            print(f"[info] Skipped {skipped_old} non-today message(s).")

    return len(new_entries)


def grab_pdf_if_needed(page, ctx) -> int:
    pdf_url, file_title = find_latest_pdf(page)
    if not pdf_url:
        print(f"[info] No PDF from {SENDER_NAME} found yet.")
        return 0

    slack_issue = None
    m = re.search(r"#\s*(\d+)", file_title or "")
    if m:
        slack_issue = int(m.group(1))

    if today_already_grabbed_issue(slack_issue):
        print(f"[skip] Already have issue #{slack_issue} or newer on disk.")
        return 0

    # Try the URL we found; if it returns HTML, convert preview URL to download URL.
    candidate_urls = [pdf_url]
    converted = preview_to_download_url(pdf_url)
    if converted and converted not in candidate_urls:
        candidate_urls.insert(0, converted)

    body = None
    used_url = None
    for url in candidate_urls:
        resp = ctx.request.get(url)
        if resp.status != 200:
            print(f"[try ] HTTP {resp.status} for {url}")
            continue
        b = resp.body()
        if b.startswith(b"%PDF"):
            body = b
            used_url = url
            break
        print(f"[try ] Not a PDF ({len(b)} bytes) from {url}")

    if body is None:
        print(f"[error] No candidate URL returned a valid PDF.")
        return 5
    print(f"[fetch] {used_url}")

    today_dir().mkdir(parents=True, exist_ok=True)
    out_path = today_dir() / build_filename(file_title)
    out_path.write_bytes(body)
    print(f"[ok] Saved {out_path}")
    return 0


def main() -> int:
    REPORTS_ROOT.mkdir(parents=True, exist_ok=True)
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)

    # `--headed`: open a visible browser and wait up to 5 min so you can sign
    # into Slack manually. Cookies persist in PROFILE_DIR, so future headless
    # scheduled runs work again. Run this once whenever the session expires.
    headed = "--headed" in sys.argv
    headless = HEADLESS and not headed
    signin_timeout = 300_000 if headed else 45_000
    if headed:
        print("[headed] Browser opening — sign into Slack if prompted. You have 5 minutes.")

    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE_DIR),
            headless=headless,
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
            page.wait_for_selector('[data-qa="message_container"]', timeout=signin_timeout)
        except Exception:
            print("[error] Message list never loaded. Re-run with --headed and sign in.")
            ctx.close()
            return 2

        page.wait_for_timeout(2_000)

        pdf_rc = grab_pdf_if_needed(page, ctx)
        scrape_messages(page)

        ctx.close()
        return pdf_rc


if __name__ == "__main__":
    sys.exit(main())
