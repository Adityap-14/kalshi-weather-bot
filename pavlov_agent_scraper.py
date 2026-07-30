"""
pavlov_agent_scraper.py

Source of record for Pavlov picks moved from the Slack PDF / POSITIONS-tab
cards to the **PAVLOV AGENT** chat tab. This script:

  1. Opens purplesalmon.xyz/pavlov-lab (persistent logged-in profile).
  2. Clicks the PAVLOV AGENT tab.
  3. Clicks the "Scan Live Weather" chip (fires live NWS + Kalshi scan).
  4. Waits for the V-protocol scan report to finish streaming.
  5. Captures the raw report text and appends it (timestamped) to:
       C:\\Reports\\PurpleSalmon\\<today>\\pavlov-agent-report.txt   (full raw, append)
       C:\\Reports\\PurpleSalmon\\<today>\\pavlov-agent-latest.txt    (latest only)
       C:\\Reports\\PurpleSalmon\\<today>\\pavlov-agent.jsonl         (structured snapshot/run)
  6. Forward-logs parsed TAKE/WATCH picks for later settlement scoring via
     pavlov_agent_settle.py.

Read-only w.r.t. trading — never clicks order/execute controls.

First-time auth: run with HEADLESS=False, sign in, return to /pavlov-lab,
press Enter. Cookies persist in PROFILE_DIR (already populated).

Exit codes: 0 ok · 2 not logged in / wrong page · 3 could not trigger scan
· 4 scan never completed.
"""

import json
import re
import sys
from datetime import date, datetime
from pathlib import Path

import requests
from playwright.sync_api import sync_playwright

import pavlov_agent_settle as _pas  # CITY_SERIES + event_code reuse

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

# Independent live Kalshi quote capture, so the forward test settles at the REAL
# fillable ask + volume — not Pavlov's stated (optimistically low) box cost.
_K_API = "https://api.elections.kalshi.com/trade-api/v2"
_ksess = requests.Session()
_ksess.headers["Accept"] = "application/json"


def _live_event_markets(series: str, d: date) -> list[dict]:
    try:
        r = _ksess.get(f"{_K_API}/markets",
                       params={"event_ticker": f"{series}-{_pas.event_code(d)}", "limit": 1000},
                       timeout=20)
        return r.json().get("markets", []) if r.status_code == 200 else []
    except Exception:
        return []


def _match_leg_market(markets: list[dict], floor_f, ceiling_f) -> dict | None:
    if floor_f is None or ceiling_f is None:
        return None
    mid = (floor_f + ceiling_f) / 2
    for m in markets:
        f, c = m.get("floor_strike"), m.get("cap_strike")
        if f is None and c is None:
            continue
        lo = f if f is not None else c - 2
        hi = c if c is not None else f + 2
        if abs((lo + hi) / 2 - mid) <= 1.0:
            return m
    return None


def _dollars_to_cents(v):
    try:
        return round(float(v) * 100)
    except (TypeError, ValueError):
        return None


def _market_quote(ticker: str):
    """Per-ticker live quote. API returns *_dollars strings (e.g. '0.1400')."""
    try:
        r = _ksess.get(f"{_K_API}/markets/{ticker}", timeout=15)
        if r.status_code != 200:
            return None, None, None
        m = r.json().get("market", {})
        ask = _dollars_to_cents(m.get("yes_ask_dollars"))
        if ask is None:
            ask = m.get("yes_ask")  # fallback to legacy cents field
        bid = _dollars_to_cents(m.get("yes_bid_dollars"))
        if bid is None:
            bid = m.get("yes_bid")
        vol = m.get("volume_fp") or m.get("volume")
        try:
            vol = int(float(vol)) if vol is not None else None
        except (TypeError, ValueError):
            pass
        return ask, bid, vol
    except Exception:
        return None, None, None


def enrich_with_live_quotes(takes: list[dict]) -> None:
    """Attach real Kalshi yes_ask + volume to each leg; add real_box_ask_cents."""
    d = date.today()
    cache: dict[str, list[dict]] = {}
    for t in takes:
        series = _pas.CITY_SERIES.get(t.get("city"))
        if not series:
            continue
        if series not in cache:
            cache[series] = _live_event_markets(series, d)
        ms = cache[series]
        ask_sum, vol, ok = 0, 0, True
        for leg in t.get("legs", []):
            m = _match_leg_market(ms, leg.get("floor_f"), leg.get("ceiling_f"))
            if not m:
                ok = False
                break
            ask, bid, lvol = _market_quote(m.get("ticker"))
            if ask is None:
                ok = False
                break
            leg["live_ask_cents"] = ask
            leg["live_bid_cents"] = bid
            leg["volume"] = lvol
            leg["ticker"] = m.get("ticker")
            ask_sum += ask
            vol += (lvol or 0)
        if ok:
            t["real_box_ask_cents"] = ask_sum
            t["box_volume"] = vol

URL = "https://purplesalmon.xyz/pavlov-lab"
REPORTS_ROOT = Path(r"C:\Reports\PurpleSalmon")
PROFILE_DIR = Path(r"C:\Reports\playwright-profile-pavlov")
HEADLESS = True

LOGIN_MARKERS = ("Sign in", "Log in", "Continue with", "Connect Wallet")
# Markers that the report has actually rendered (scan produced output).
REPORT_START_MARKERS = ("PROTOCOL ANALYSIS", "MARKET CATALOG", "MACRO OVERVIEW")
# Marker that the report has finished streaming (it always ends with this).
REPORT_END_MARKERS = ("Past performance", "DISCLAIMER", "does not execute trades")

MAX_SCAN_WAIT_S = 240
POLL_S = 5


def today_dir() -> Path:
    d = REPORTS_ROOT / date.today().isoformat()
    d.mkdir(parents=True, exist_ok=True)
    return d


def _slice_report(body: str) -> str:
    """Extract just the scan report from the full page body text."""
    lines = body.split("\n")
    start = None
    for i, ln in enumerate(lines):
        if any(m in ln for m in REPORT_START_MARKERS):
            # Back up to a 'V.. PROTOCOL' title line if it's a line or two above.
            start = i
            for k in range(max(0, i - 3), i):
                if "PROTOCOL" in lines[k].upper():
                    start = k
                    break
            break
    if start is None:
        return ""
    end = len(lines)
    for j in range(len(lines) - 1, start, -1):
        if any(m in lines[j] for m in REPORT_END_MARKERS):
            end = j + 1
            break
    return "\n".join(lines[start:end]).strip()


# --- lightweight parsers for the forward-log ledger -------------------------

def _cents(s: str):
    m = re.search(r"(\d+)\s*¢", s or "")
    return int(m.group(1)) if m else None


def _parse_leg(tok: str) -> dict | None:
    """Parse one box leg token: '91°-92°', '≤72°', '<72°', '≥93°', '>93°'."""
    tok = tok.strip()
    m = re.search(r"(\d+)\s*°?\s*[-–]\s*(\d+)\s*°?", tok)
    if m:
        return {"floor_f": int(m.group(1)), "ceiling_f": int(m.group(2)), "raw": tok}
    m = re.search(r"[≤<]\s*(\d+)", tok)
    if m:
        return {"floor_f": None, "ceiling_f": int(m.group(1)), "raw": tok}
    m = re.search(r"[≥>]\s*(\d+)", tok)
    if m:
        return {"floor_f": int(m.group(1)), "ceiling_f": None, "raw": tok}
    return None


def parse_takes(report: str) -> list[dict]:
    """Parse '✅ TAKE: City — Box A + B' blocks into structured picks.

    Handles numeric legs ('91°-92°') AND edge legs ('≤72°', '≥93°'). Captures
    city, the two bucket legs and their entry prices, confidence, anchor.
    """
    picks = []
    # Header up to the trailing ' — FULLY VERIFIED' / end of line.
    take_re = re.compile(
        r"TAKE:\s*([A-Za-z .]+?)\s*[—-]\s*Box\s*(.+?)\s*(?:[—-]\s*(?:FULLY\s+)?VERIFIED|\n|$)",
    )
    for m in take_re.finditer(report):
        city = m.group(1).strip()
        leg_toks = [t for t in re.split(r"\s*\+\s*", m.group(2)) if t.strip()]
        legs = [lg for lg in (_parse_leg(t) for t in leg_toks) if lg]
        if not legs:
            continue
        # Scan a window after the header for prices, confidence, anchor.
        window = report[m.end(): m.end() + 1400]
        # "Buy YES on 91°-92° at 75¢ + YES on 89°-90° at 11¢" (legs may be edge buckets)
        prices = re.findall(r"YES on\s*[^,\n]+?\s*at\s*(\d+)¢", window)
        for i, p in enumerate(prices[: len(legs)]):
            legs[i]["entry_cents"] = int(p)
        conf = re.search(r"Confidence Score:\s*(\d+)%", window)
        anchor = re.search(r"Physical Anchor:\s*([A-Za-z0-9 /\-]+)", window)
        box_cost = re.search(r"Cost:\s*\d+¢\s*\+\s*\d+¢\s*=\s*(\d+)¢", window)
        picks.append({
            "city": city,
            "legs": legs,
            "box_cost_cents": int(box_cost.group(1)) if box_cost else None,
            "confidence_pct": int(conf.group(1)) if conf else None,
            "anchor": anchor.group(1).strip() if anchor else None,
        })
    return picks


def parse_catalog(report: str) -> list[dict]:
    """Parse the STEP 2-3 cross-reference rows: city, NWS, actual, market-implied."""
    rows = []
    # "Chicago    71°F ... 64°F ... 73°F ... 2°F ..." — pull city + the °F figures.
    line_re = re.compile(
        r"^([A-Za-z][A-Za-z .]+?)\s+(\d+)°F.*?(\d+)°F.*?(\d+)°F",
    )
    for ln in report.split("\n"):
        if "°F" not in ln:
            continue
        m = line_re.match(ln.strip())
        if m and m.group(1).strip() not in ("City",):
            rows.append({
                "city": m.group(1).strip(),
                "nws_f": int(m.group(2)),
                "actual_running_f": int(m.group(3)),
            })
    return rows


def capture(page) -> str:
    """Trigger a scan and return the finished report text."""
    page.get_by_role("button", name="PAVLOV AGENT").first.click(timeout=8000)
    page.wait_for_timeout(2500)

    # Fire the scan via the chip; fall back to the bottom Scan button / typing.
    triggered = False
    for name, fn in [
        ("chip Scan Live Weather", lambda: page.get_by_text("Scan Live Weather", exact=False).first.click(timeout=6000)),
        ("button Scan", lambda: page.get_by_role("button", name="Scan", exact=True).first.click(timeout=6000)),
    ]:
        try:
            fn()
            print(f"[trigger] scan fired via {name}")
            triggered = True
            break
        except Exception as e:
            print(f"[trigger] {name} failed: {str(e)[:80]}")
    if not triggered:
        try:
            box = page.get_by_placeholder("Ask me about today's weather positions...")
            box.fill("scan")
            box.press("Enter")
            print("[trigger] scan fired via text input")
            triggered = True
        except Exception as e:
            print(f"[trigger] text input failed: {str(e)[:80]}")
    if not triggered:
        return ""

    # Poll until the report rendered AND finished (stable length + end marker).
    elapsed = 0
    last_len = -1
    stable = 0
    report = ""
    while elapsed < MAX_SCAN_WAIT_S:
        page.wait_for_timeout(POLL_S * 1000)
        elapsed += POLL_S
        body = page.locator("body").inner_text()
        started = any(m in body for m in REPORT_START_MARKERS)
        ended = any(m in body for m in REPORT_END_MARKERS)
        cur = len(body)
        if started:
            if cur == last_len:
                stable += 1
            else:
                stable = 0
            last_len = cur
            if ended and stable >= 2:
                report = _slice_report(body)
                print(f"[scan] complete after {elapsed}s ({len(report)} chars)")
                break
    if not report:
        body = page.locator("body").inner_text()
        report = _slice_report(body)
    return report


def main() -> int:
    out_raw = today_dir() / "pavlov-agent-report.txt"
    out_latest = today_dir() / "pavlov-agent-latest.txt"
    out_jsonl = today_dir() / "pavlov-agent.jsonl"
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE_DIR),
            headless=HEADLESS,
            viewport={"width": 1400, "height": 1600},
            user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/131.0.0.0 Safari/537.36"),
            args=["--disable-blink-features=AutomationControlled"],
            ignore_default_args=["--enable-automation"],
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(URL, wait_until="domcontentloaded")
        page.wait_for_timeout(3500)
        try:
            page.wait_for_load_state("networkidle", timeout=12000)
        except Exception:
            pass

        body = page.locator("body").inner_text()
        if any(m in body for m in LOGIN_MARKERS) or "pavlov-lab" not in page.url.lower():
            print(f"[error] not logged in / wrong page. url={page.url}")
            if not HEADLESS:
                print("[wait] sign in, return to Pavlov Lab, press Enter...")
                input()
            else:
                ctx.close()
                return 2

        report = capture(page)
        if not report:
            print("[error] scan never produced a report")
            ctx.close()
            return 3

        ts = datetime.now().isoformat(timespec="seconds")
        with out_raw.open("a", encoding="utf-8") as f:
            f.write(f"\n{'='*78}\n[{ts}]\n{'='*78}\n{report}\n")
        out_latest.write_text(report, encoding="utf-8")

        takes = parse_takes(report)
        enrich_with_live_quotes(takes)  # real fillable ask + volume
        catalog = parse_catalog(report)
        snapshot = {
            "ts": ts,
            "protocol": (re.search(r"(V\d+ PROTOCOL[^\n]*)", report) or [None, None])[1]
            if re.search(r"(V\d+ PROTOCOL[^\n]*)", report) else None,
            "takes": takes,
            "catalog": catalog,
            "report_chars": len(report),
        }
        with out_jsonl.open("a", encoding="utf-8") as f:
            f.write(json.dumps(snapshot) + "\n")

        print(f"[ok] report -> {out_raw}")
        print(f"[ok] {len(takes)} TAKE picks, {len(catalog)} catalog rows -> {out_jsonl}")
        for t in takes:
            legs = " + ".join(f"{l['floor_f']}-{l['ceiling_f']}" for l in t["legs"])
            real = t.get("real_box_ask_cents")
            vol = t.get("box_volume")
            real_str = f" | REAL ask={real}¢ vol={vol}" if real is not None else " | (no live quote)"
            print(f"      TAKE {t['city']:<14} {legs:<16} conf={t['confidence_pct']} "
                  f"stated={t['box_cost_cents']}¢{real_str} {t['anchor']}")
        ctx.close()
        return 0


if __name__ == "__main__":
    sys.exit(main())
