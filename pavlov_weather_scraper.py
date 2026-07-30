"""
pavlov_weather_scraper.py — scraper for the REDESIGNED purplesalmon.xyz (~7/2/2026).

The old PAVLOV AGENT chat tab (Scan Live Weather chip -> streamed V-protocol text report)
was replaced by a PAVLOV WEATHER card UI: LAYOUT/POSITIONS/TERMINAL views with per-city
cards (status STRONG SETUP / WATCHING / PASSED / CLOSED, anchor, confidence tier, box cost,
margin, actual high, NWS vs market divergence, warnings). This scraper:

  1. Opens purplesalmon.xyz/pavlov-lab (persistent profile on Windows; fresh on Pi if public).
  2. Clicks the PAVLOV WEATHER tab, fires SCAN LIVE WEATHER, waits for completion.
  3. Expands every SHOW DETAILS, captures the full body text.
  4. Parses per-city CARDS (+ leg/price regexes from the details) into the SAME jsonl schema
     the old scraper produced, so pavlov_agent_adapter / settle / 2pm-qualifier keep working:
       <day>/pavlov-agent-latest.txt   (latest full text)
       <day>/pavlov-agent-report.txt   (append, timestamped)
       <day>/pavlov-agent.jsonl        ({ts, protocol, takes:[...], catalog:[...], cards:[...]})

Cross-platform: Windows -> C:\\Reports\\PurpleSalmon\\<date>\\ (profile C:\\Reports\\playwright-
profile-pavlov); Pi/Linux -> ~/PurpleSalmon/<date>/ (profile ~/pw-profile-pavlov).
READ-ONLY: never clicks ADD POSITION / CLOSE / order controls.
Exit codes: 0 ok · 2 page wrong/login wall · 3 scan not triggered · 4 no cards parsed.
"""
from __future__ import annotations
import json, os, re, sys
from datetime import date, datetime
from pathlib import Path

from playwright.sync_api import sync_playwright

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

IS_WIN = os.name == "nt"
ROOT = Path(r"C:\Reports\PurpleSalmon") if IS_WIN else Path.home() / "PurpleSalmon"
PROFILE = Path(r"C:\Reports\playwright-profile-pavlov") if IS_WIN else Path.home() / "pw-profile-pavlov"
URL = "https://purplesalmon.xyz/pavlov-lab"
HEADLESS = True
MAX_SCAN_WAIT_S = 180
POLL_S = 5

STATUSES = ("STRONG SETUP", "STRONG SETUPS", "WATCHING", "PASSED", "CLOSED", "TAKE")
TIER_CONF = {"HIGH": 95, "MODERATE": 90, "LOW": 80}


def today_dir() -> Path:
    d = ROOT / date.today().isoformat()
    d.mkdir(parents=True, exist_ok=True)
    return d


def _parse_leg(tok: str):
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


def parse_cards(body: str) -> list[dict]:
    """Split the page text into per-city cards: a card starts at a line whose NEXT line is 'LIVE'."""
    lines = [ln.strip() for ln in body.split("\n")]
    starts = [i for i in range(len(lines) - 1) if lines[i + 1] == "LIVE" and lines[i]
              and not lines[i].startswith(("⚠", "📋", "📈"))]
    cards = []
    for n, i in enumerate(starts):
        end = starts[n + 1] if n + 1 < len(starts) else len(lines)
        blk = lines[i:end]
        txt = "\n".join(blk)
        card = {"city": blk[0], "status": None, "anchor": None, "tier": None,
                "box_cost_cents": None, "margin_cents": None, "actual_high_f": None,
                "nws_div_f": None, "nws_f": None, "mkt_f": None,
                "warnings": [ln for ln in blk if ln.startswith(("⚠", "📋", "📈", "⚠️"))],
                "settled_bucket": None, "legs": [], "leg_prices": []}
        # status + anchor + tier live in the first ~6 lines after LIVE
        for ln in blk[2:8]:
            u = ln.upper()
            if card["status"] is None and any(u == s or u.startswith(s) for s in STATUSES):
                card["status"] = u
                continue
            if "CONFIDENCE TIER" in u:
                card["tier"] = u.replace("CONFIDENCE TIER", "").strip()
                break
            if card["status"] is not None and card["anchor"] is None and ln and not ln.isdigit():
                card["anchor"] = ln
        # labeled numerics: value is on the next non-empty line after the label
        def after(label):
            for k, ln in enumerate(blk):
                if ln.upper() == label:
                    for v in blk[k + 1:k + 4]:
                        if v:
                            return v
            return None
        v = after("BOX COST")
        if v:
            m = re.search(r"(\d+)\s*¢", v)
            card["box_cost_cents"] = int(m.group(1)) if m else None
        v = after("MARGIN")
        if v:
            m = re.search(r"(\d+)\s*¢", v)
            card["margin_cents"] = int(m.group(1)) if m else None
        v = after("ACTUAL HIGH")
        if v:
            m = re.search(r"(\d+)\s*°F", v)
            card["actual_high_f"] = int(m.group(1)) if m else None
        v = after("NWS DIV")
        if v:
            m = re.search(r"([\d.]+)\s*°F", v)
            card["nws_div_f"] = float(m.group(1)) if m else None
        m = re.search(r"NWS:\s*(\d+)°", txt)
        card["nws_f"] = int(m.group(1)) if m else None
        m = re.search(r"MKT:\s*(\d+)°", txt)
        card["mkt_f"] = int(m.group(1)) if m else None
        m = re.search(r"Market settled\s*[—-]\s*(.+?)\s*at\s*(\d+)¢", txt)
        if m:
            card["settled_bucket"] = m.group(1).strip()
        # legs + prices from the details text (old formats kept as fallbacks)
        m = re.search(r"Box\s+([^\n]+?)(?:\s*[—-]|\n)", txt)
        if m:
            toks = re.split(r"\s*\+\s*", m.group(1))
            card["legs"] = [lg for lg in (_parse_leg(t) for t in toks) if lg]
        prices = re.findall(r"YES on\s*[^,\n]+?\s*at\s*(\d+)¢", txt)
        card["leg_prices"] = [int(p) for p in prices]
        for j, p in enumerate(card["leg_prices"][: len(card["legs"])]):
            card["legs"][j]["entry_cents"] = p
        cards.append(card)
    return cards


def cards_to_takes(cards: list[dict]) -> list[dict]:
    """Old-schema takes: actionable cards only (not PASSED/CLOSED, real box cost, legs parsed)."""
    takes = []
    for c in cards:
        st = (c.get("status") or "").upper()
        if st.startswith(("PASSED", "CLOSED")):
            continue
        cost = c.get("box_cost_cents")
        if not cost or not (1 <= cost <= 94) or not c.get("legs"):
            continue
        takes.append({"city": c["city"], "legs": c["legs"], "box_cost_cents": cost,
                      "confidence_pct": TIER_CONF.get((c.get("tier") or "").upper()),
                      "anchor": c.get("anchor"), "status": st})
    return takes


def capture(page) -> str:
    page.get_by_role("button", name="PAVLOV WEATHER").first.click(timeout=10000)
    page.wait_for_timeout(2500)
    try:
        page.get_by_text("SCAN LIVE WEATHER", exact=False).first.click(timeout=6000)
        print("[trigger] SCAN LIVE WEATHER fired")
    except Exception as e:
        print(f"[trigger] scan chip not clickable ({str(e)[:60]}); relying on auto-scan")
    last, stable, elapsed = -1, 0, 0
    body = ""
    while elapsed < MAX_SCAN_WAIT_S:
        page.wait_for_timeout(POLL_S * 1000)
        elapsed += POLL_S
        body = page.locator("body").inner_text()
        if "SCANNING" not in body and len(body) == last:
            stable += 1
        else:
            stable = 0
        last = len(body)
        if stable >= 2:
            break
    # expand all SHOW DETAILS (legs/prices live in the expanded card)
    try:
        dets = page.get_by_text("SHOW DETAILS", exact=True).all()
        for d in dets[:25]:
            try:
                d.click(timeout=1500)
                page.wait_for_timeout(250)
            except Exception:
                pass
        if dets:
            page.wait_for_timeout(1200)
            body = page.locator("body").inner_text()
            print(f"[details] expanded {len(dets)} cards")
    except Exception:
        pass
    return body


def main() -> int:
    out_raw = today_dir() / "pavlov-agent-report.txt"
    out_latest = today_dir() / "pavlov-agent-latest.txt"
    out_jsonl = today_dir() / "pavlov-agent.jsonl"
    PROFILE.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        launch_kw = {}
        if not IS_WIN and Path("/usr/bin/chromium").exists():
            launch_kw["executable_path"] = "/usr/bin/chromium"   # Pi: system chromium (eb-bot pattern)
        ctx = pw.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE), headless=HEADLESS, **launch_kw,
            viewport={"width": 1400, "height": 2400},
            user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
            args=["--disable-blink-features=AutomationControlled"],
            ignore_default_args=["--enable-automation"])
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(URL, wait_until="domcontentloaded")
        page.wait_for_timeout(4000)
        body0 = page.locator("body").inner_text()
        if "PAVLOV WEATHER" not in body0:
            print(f"[error] PAVLOV WEATHER tab not found. url={page.url}")
            ctx.close()
            return 2
        body = capture(page)
        ctx.close()
    if not body:
        print("[error] no page text captured")
        return 3
    cards = parse_cards(body)
    if not cards:
        print("[error] 0 cards parsed — UI changed again? raw saved for diagnosis")
        out_latest.write_text(body, encoding="utf-8")
        return 4
    takes = cards_to_takes(cards)
    ts = datetime.now().isoformat(timespec="seconds")
    with out_raw.open("a", encoding="utf-8") as f:
        f.write(f"\n{'='*78}\n[{ts}] (card-UI scraper)\n{'='*78}\n{body}\n")
    out_latest.write_text(body, encoding="utf-8")
    snapshot = {"ts": ts, "protocol": "CARD-UI v1 (post-7/2 redesign)",
                "takes": takes,
                "catalog": [{"city": c["city"], "nws_f": c["nws_f"], "mkt_f": c["mkt_f"],
                             "actual_running_f": c["actual_high_f"]} for c in cards],
                "cards": cards, "report_chars": len(body)}
    with out_jsonl.open("a", encoding="utf-8") as f:
        f.write(json.dumps(snapshot) + "\n")
    print(f"[ok] {len(cards)} cards, {len(takes)} takes -> {out_jsonl}")
    for c in cards:
        print(f"      {c['city']:<14} {str(c['status']):<12} box={c['box_cost_cents']} "
              f"tier={c['tier']} anchor={c['anchor']} legs={len(c['legs'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
