"""
pavlov_scraper.py

Logs into purplesalmon.xyz, clicks Scan Live Weather on the Positions tab,
waits 30s, scrapes the page, and writes a clean structured report mirroring
the on-screen layout.

First run: HEADLESS = False. Sign in manually if needed, return to /pavlov-lab,
then press Enter in the terminal. Cookies persist in PROFILE_DIR.
"""

import re
import sys
from datetime import date, datetime
from pathlib import Path

from playwright.sync_api import sync_playwright

POSITIONS_URL = "https://purplesalmon.xyz/pavlov-lab"
REPORTS_ROOT = Path(r"C:\Reports\PurpleSalmon")
PROFILE_DIR = Path(r"C:\Reports\playwright-profile-pavlov")
HEADLESS = True

TILE_LABELS = [
    "ASSETS UNDER MANAGEMENT",
    "DEPLOYED",
    "PROFIT POTENTIAL",
    "WIN RATE",
    "SIGNALS",
    "RESERVE",
]

CARD_FIELDS = ["BOX COST", "MARGIN", "ACTUAL HIGH", "NWS DIV", "EXP. PROFIT"]


def parse_scan_status(lines):
    out = []
    for line in lines[:15]:
        s = line.strip()
        if s.startswith("Scanned ") or s.startswith("NWS:"):
            out.append(s)
    return out


def parse_tiles(lines):
    tiles = {}
    for i, line in enumerate(lines):
        label = line.strip()
        if label in TILE_LABELS:
            for j in range(i + 1, min(i + 6, len(lines))):
                v = lines[j].strip()
                if v and v != "CLICK TO EDIT":
                    tiles[label] = v
                    break
    return tiles


def parse_market_overview(lines):
    start = None
    for i, line in enumerate(lines):
        if line.strip().startswith("CITY") and "NWS HIGH" in line:
            start = i + 1
            break
    if start is None:
        return []

    tokens = []
    for line in lines[start:]:
        s = line.strip()
        if s in TILE_LABELS:
            break
        for t in line.split("\t"):
            t = t.strip()
            if t:
                tokens.append(t)

    rows = []
    for i in range(0, len(tokens) - 7, 8):
        rows.append(tokens[i : i + 8])
    return rows


def parse_positions(lines):
    full = "\n".join(lines)
    # Each card ends at either "SHOW DETAILS" (collapsed) or "HIDE DETAILS"
    # (expanded) — both are valid card terminators.
    chunks = re.split(r"(?:SHOW|HIDE) DETAILS", full)
    cards = []
    for chunk in chunks[:-1]:
        block_lines = [l.strip() for l in chunk.split("\n")]
        # Card starts at a city name. Find the last line of form: city, then LIVE
        live_idx = None
        for i, l in enumerate(block_lines):
            if l == "LIVE" and i > 0 and block_lines[i - 1]:
                live_idx = i
        if live_idx is None:
            continue
        try:
            city = block_lines[live_idx - 1]
            status = block_lines[live_idx + 1] if live_idx + 1 < len(block_lines) else ""
            strategy = block_lines[live_idx + 2] if live_idx + 2 < len(block_lines) else ""
            confidence = ""
            for off in range(3, 6):
                if live_idx + off < len(block_lines):
                    cand = block_lines[live_idx + off]
                    if cand.endswith("%"):
                        confidence = cand
                        break
        except Exception:
            continue

        # Pull field values by label
        fields = {}
        for label in CARD_FIELDS:
            try:
                idx = block_lines.index(label, live_idx)
                for k in range(idx + 1, min(idx + 4, len(block_lines))):
                    v = block_lines[k]
                    if v:
                        fields[label] = v
                        break
            except ValueError:
                pass

        nws = ""
        mkt = ""
        warnings = []
        for l in block_lines[live_idx:]:
            if l.startswith("NWS:") and "MKT" not in l:
                nws = l.replace("NWS:", "").strip()
            elif l.startswith("MKT:"):
                mkt = l.replace("MKT:", "").strip()
            elif l.startswith("⚠"):
                warnings.append(l)

        # Detail blocks (only present if SHOW DETAILS was clicked)
        block_text = "\n".join(block_lines)

        # LIMIT ORDERS — lines like "YES 84°-85° @$1.00 (max: $1.03) ×175"
        limit_orders = []
        for m in re.finditer(
            r"(YES|NO)\s+(\d+)°[-–](\d+)°\s+@\$?([\d.]+)(?:\s*\(max:\s*\$?([\d.]+)\))?\s*[x×](\d+)",
            block_text,
        ):
            limit_orders.append({
                "side": m.group(1),
                "floor_f": int(m.group(2)),
                "ceiling_f": int(m.group(3)),
                "price_dollars": float(m.group(4)),
                "max_dollars": float(m.group(5)) if m.group(5) else None,
                "count": int(m.group(6)),
            })

        # SOURCE CROSS-REFERENCE — lines like "NWS_POINT 84°F 40% LIVE"
        sources = []
        for m in re.finditer(
            r"\b(NWS_POINT|OPEN_METEO|NWS_ACTUAL|CURRENT)\s+(\d+)°F\s+(\d+)?%?\s*(LIVE|HIGH|STALE)?",
            block_text,
        ):
            sources.append({
                "name": m.group(1),
                "forecast_f": int(m.group(2)),
                "weight_pct": int(m.group(3)) if m.group(3) else None,
                "status": m.group(4),
            })

        # V4 PROBABILITY ENGINE — Forecast Center, Forecast Std Dev
        v4 = {}
        for label, key in [("Forecast Center", "center_f"), ("Forecast Std Dev", "std_dev_f")]:
            m = re.search(rf"{label}\s*\n?\s*([\d.]+)°F|{label}\s*\n?\s*±([\d.]+)°F", block_text)
            if m:
                v4[key] = float(m.group(1) or m.group(2))

        cards.append(
            {
                "city": city,
                "status": status,
                "strategy": strategy,
                "confidence": confidence,
                "fields": fields,
                "nws": nws,
                "mkt": mkt,
                "warnings": warnings,
                "limit_orders": limit_orders,
                "sources": sources,
                "v4_engine": v4,
            }
        )
    return cards


def format_report(raw: str) -> str:
    lines = raw.split("\n")
    status_lines = parse_scan_status(lines)
    tiles = parse_tiles(lines)
    rows = parse_market_overview(lines)
    cards = parse_positions(lines)

    out = []
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    out.append("=" * 78)
    out.append(f"[{timestamp}]")
    out.append("=" * 78)

    if status_lines:
        out.append("\nSCAN STATUS")
        for s in status_lines:
            out.append(f"  {s}")

    out.append("\nSUMMARY")
    pretty = {
        "ASSETS UNDER MANAGEMENT": "Assets Under Management",
        "DEPLOYED": "Deployed",
        "PROFIT POTENTIAL": "Profit Potential",
        "WIN RATE": "Win Rate",
        "SIGNALS": "Signals",
        "RESERVE": "Reserve",
    }
    for k in TILE_LABELS:
        out.append(f"  {pretty[k]:<24}: {tiles.get(k, '—')}")

    out.append("\nMARKET OVERVIEW")
    headers = ["City", "NWS High", "Actual", "Mkt Impl", "Div", "Signal", "Top Anchor", "Tier"]
    widths = [14, 9, 9, 9, 7, 7, 22, 5]
    header_line = "  " + "".join(f"{h:<{w}}" for h, w in zip(headers, widths))
    out.append(header_line)
    for r in rows:
        out.append("  " + "".join(f"{c:<{w}}" for c, w in zip(r, widths)))

    out.append("\nPOSITIONS")
    for c in cards:
        head = f"{c['city']} · {c['strategy']} · {c['status']} · {c['confidence']}".strip(" ·")
        out.append(f"\n  {head}")
        f = c["fields"]
        line_parts = []
        for label, key in [
            ("Box Cost", "BOX COST"),
            ("Margin", "MARGIN"),
            ("Actual High", "ACTUAL HIGH"),
            ("NWS Div", "NWS DIV"),
            ("Exp Profit", "EXP. PROFIT"),
        ]:
            if key in f:
                line_parts.append(f"{label}: {f[key]}")
        if line_parts:
            out.append("    " + "   ".join(line_parts))
        if c["nws"] or c["mkt"]:
            out.append(f"    NWS: {c['nws']}   MKT: {c['mkt']}")
        for w in c["warnings"]:
            out.append(f"    {w}")

    return "\n".join(out) + "\n"


def main() -> int:
    output_log = REPORTS_ROOT / date.today().isoformat() / "pavlov-scan.txt"
    output_log.parent.mkdir(parents=True, exist_ok=True)
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE_DIR),
            headless=HEADLESS,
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
        page.goto(POSITIONS_URL, wait_until="domcontentloaded")
        page.wait_for_timeout(3_000)

        if "pavlov-lab" not in page.url.lower():
            if HEADLESS:
                print(f"[error] Not on Pavlov Lab page. URL: {page.url}")
                ctx.close()
                return 2
            print("[wait] Sign in, return to Pavlov Lab, then press Enter here...")
            input()

        try:
            page.get_by_role("button", name="POSITIONS").first.click(timeout=5_000)
        except Exception:
            try:
                page.get_by_text("POSITIONS", exact=True).first.click(timeout=5_000)
            except Exception:
                pass
        page.wait_for_timeout(1_500)

        # Wait for page to settle before searching for button — Pavlov's
        # SPA sometimes hasn't rendered the button within first 10s.
        try:
            page.wait_for_load_state("networkidle", timeout=15_000)
        except Exception:
            pass  # networkidle is best-effort; continue regardless

        # Try multiple selectors in fallback chain, longer per-attempt timeout.
        # Past failures (5/15, 5/19, 5/20) all hit 10s ceiling with default selector.
        clicked = False
        last_err = None
        selectors = [
            ("role+name", lambda: page.get_by_role("button", name="SCAN LIVE WEATHER").first.click(timeout=30_000)),
            ("text-exact", lambda: page.get_by_text("SCAN LIVE WEATHER", exact=True).first.click(timeout=30_000)),
            ("text-partial", lambda: page.get_by_text("SCAN LIVE WEATHER", exact=False).first.click(timeout=30_000)),
            ("text-lower", lambda: page.get_by_text("Scan Live Weather", exact=False).first.click(timeout=30_000)),
        ]
        for label, attempt in selectors:
            try:
                attempt()
                print(f"[ok] Scan Live Weather clicked via {label}")
                clicked = True
                break
            except Exception as e:
                last_err = e
                continue

        if not clicked:
            print(f"[error] Could not click Scan Live Weather after 4 selector attempts: {last_err}")
            ctx.close()
            return 3

        # Pavlov scans take 30-90+ seconds depending on load. Poll until we
        # see actual REC count > 0 (or hit a hard cap).
        import re as _re_wait
        max_wait_s = 120
        poll_interval_s = 5
        elapsed = 0
        last_rec = 0
        while elapsed < max_wait_s:
            page.wait_for_timeout(poll_interval_s * 1000)
            elapsed += poll_interval_s
            body_now = page.locator("body").inner_text()
            m = _re_wait.search(r"(\d+)\s*REC\s*/\s*(\d+)\s*WATCH", body_now)
            if m:
                rec, watch = int(m.group(1)), int(m.group(2))
                if rec > last_rec:
                    last_rec = rec
                # Consider scan complete when count stabilizes after first non-zero
                if rec > 0 and elapsed >= 30:
                    # Give 10 more seconds for slow position cards to render
                    page.wait_for_timeout(10_000)
                    break
        print(f"[scan] completed after {elapsed}s with {last_rec} REC")

        # Expand every position card by clicking its "SHOW DETAILS" toggle.
        # This unlocks LIMIT ORDERS, SOURCE CROSS-REFERENCE, and V4 ENGINE blocks.
        show_buttons = page.get_by_text("SHOW DETAILS", exact=False).all()
        print(f"[detail] {len(show_buttons)} SHOW DETAILS buttons to click")
        for i, btn in enumerate(show_buttons):
            try:
                btn.scroll_into_view_if_needed(timeout=2_000)
                btn.click(timeout=2_000)
                page.wait_for_timeout(150)
            except Exception:
                pass  # already expanded or detached — skip
        page.wait_for_timeout(1_500)

        raw = page.locator("body").inner_text()
        report = format_report(raw)

        with output_log.open("a", encoding="utf-8") as f:
            f.write("\n" + report)

        # Also emit structured JSON with per-city live Kalshi prices, so the
        # paper watcher (and future Kalshi adapter) can use real fills.
        import json as _json
        import re as _re
        lines = raw.split("\n")
        cards_parsed = parse_positions(lines)
        tiles_parsed = parse_tiles(lines)
        rows_parsed = parse_market_overview(lines)

        def _cents(s: str) -> int | None:
            m = _re.search(r"(\d+)\s*¢", s or "")
            return int(m.group(1)) if m else None

        def _degrees(s: str) -> float | None:
            m = _re.search(r"(-?\d+(?:\.\d+)?)\s*°", s or "")
            return float(m.group(1)) if m else None

        def _dollars(s: str) -> float | None:
            m = _re.search(r"\$\s*(-?\d+(?:\.\d+)?)", s or "")
            return float(m.group(1)) if m else None

        structured_cards = []
        for c in cards_parsed:
            f = c.get("fields") or {}
            structured_cards.append({
                "city": c.get("city"),
                "status": c.get("status"),
                "strategy": c.get("strategy"),
                "confidence_pct": _cents(c.get("confidence", "%")) or
                                  (int(c["confidence"].rstrip("%")) if c.get("confidence","").endswith("%") else None),
                "box_cost_cents": _cents(f.get("BOX COST", "")),
                "margin_cents": _cents(f.get("MARGIN", "")),
                "actual_high_f": _degrees(f.get("ACTUAL HIGH", "")),
                "nws_div_f": _degrees(f.get("NWS DIV", "")),
                "expected_profit_dollars": _dollars(f.get("EXP. PROFIT", "")),
                "nws_f": _degrees(c.get("nws", "")),
                "mkt_implied_f": _degrees(c.get("mkt", "")),
                "warnings": c.get("warnings", []),
                "limit_orders": c.get("limit_orders", []),
                "sources": c.get("sources", []),
                "v4_engine": c.get("v4_engine", {}),
            })

        json_payload = {
            "captured_at": datetime.now().isoformat(timespec="seconds"),
            "tiles": tiles_parsed,
            "market_overview_rows": rows_parsed,
            "position_cards": structured_cards,
        }
        json_path = output_log.parent / "pavlov-scan.json"
        json_path.write_text(_json.dumps(json_payload, indent=2), encoding="utf-8")

        # Append snapshot to pavlov-history.jsonl for backtest replay.
        # Each line is a full scan snapshot — preserves V12 conf drift, sources,
        # etc. across the day. Previously pavlov-scan.json was overwritten and
        # all intraday changes lost.
        hist_path = output_log.parent / "pavlov-history.jsonl"
        snapshot = {
            "ts": json_payload["captured_at"],
            "tiles": tiles_parsed,
            "position_cards": structured_cards,
        }
        with hist_path.open("a", encoding="utf-8") as hf:
            hf.write(_json.dumps(snapshot) + "\n")

        print(f"[ok] Appended structured report to {output_log}")
        print(f"[ok] Appended scan snapshot to {hist_path}")
        ctx.close()
        return 0


if __name__ == "__main__":
    sys.exit(main())
