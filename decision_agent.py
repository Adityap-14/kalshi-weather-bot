"""
decision_agent.py

Dry-run decision agent for the Purple Salmon Experiment.

Inputs (all read from C:\\Reports\\PurpleSalmon\\):
  - System prompt + framework (this file)
  - Last 6 days' summary.md      (cached prefix — stable until day rolls)
  - Today's PDF text             (today's full plan)
  - Today's Pavlov scan text     (live market / station snapshot)
  - Today's forecast-check.json  (independent NWS + Open-Meteo verification)
  - Today's slack-messages.txt   (rescan alerts, OM corrections)

Output:
  - C:\\Reports\\PurpleSalmon\\<today>\\decisions.json   (machine-readable)
  - C:\\Reports\\PurpleSalmon\\<today>\\decisions.md     (human-readable)

This is DRY-RUN — no orders are placed.

Env: ANTHROPIC_API_KEY
"""

import json
import os
import re
import sys
from datetime import date, datetime
from pathlib import Path

from pypdf import PdfReader

from decision_matrix import LiveSignals, MatrixDecision, score_position, explain_breakdown
from llm_client import call_tool, LLMError

REPORTS_ROOT = Path(r"C:\Reports\PurpleSalmon")
MODEL = "claude-sonnet-4-6"
ACCOUNT_CAPITAL = 100.0
DAILY_MAX_LOSS = 20.0
HISTORY_DEPTH = 6
# Bump when the extraction tool_schema changes — included in the PDF-extraction
# cache key so a schema change re-runs the LLM instead of serving a stale
# extraction missing the new fields. "v2" = added Maxwell momentum-leg fields.
EXTRACTION_SCHEMA_VERSION = "v3-momentum-prompt"

SYSTEM_PROMPT = """You are the data-extraction agent for the Purple Salmon
Experiment — a verified-meteorology vs. prediction-market arbitrage strategy
running on Kalshi weather contracts.

# Your job
You DO NOT decide ENTER / WATCH / SKIP. A deterministic Python matrix does that
from the structured fields you extract. Your only job is to read the inputs
and emit, per position, the exact structured data the matrix needs.

# Required completeness
- The `positions` array MUST cover every PDF-APPROVED city.
- The `skipped_or_blocked` array MUST cover EVERY city the PDF explicitly
  blocks, auto-passes, watches, or removes — including A4 BLOCKED cities like
  Chicago/DC/Phoenix when applicable. One entry per blocked/passed city with
  the PDF's stated reason. Do NOT leave this array empty when the PDF
  contains a PASS/BLOCKED/AUTO-PASS list.

# Exit playbook extraction (NEW 5/21)
- Each Maxwell pick has an EXIT PLAYBOOK table with time-keyed instructions like:
    Time     | Reading      | Action
    10 AM    | KAUS >= 86F? | Enter 3% if yes
    12 PM    | 87-89F       | Hold. Monitor radar.
    1 PM     | 89-90F       | Lower leg territory
    2 PM     | 90-91F       | EXIT upper leg
    Anytime  | Storms 1-2PM | SELL — storm suppression
- Extract this as `exit_playbook` array — one object per row.
- Preserve original time strings ("10 AM CDT") and conditions exactly as written.
- If a pick has no exit playbook table, return empty array [].

# Inputs you'll receive
1. Last 6 day summaries (historical context — V7 protocol calibration, prior outcomes)
2. Today's full PDF text from Maxwell Wojcik (the publisher's research)
3. Today's Pavlov scan (live market overview + position cards from purplesalmon.xyz)
4. Today's independent forecast cross-check (fresh NWS + Open-Meteo for all 20 cities)
5. Today's slack-channel updates (rescan alerts, OM corrections, etc.)

# Account constraints (HARD)
- Capital: $100
- Daily max loss: $20 (kill switch if cumulative day P&L ≤ −$20)
- Position sizes scale from the PDF's hypothetical $10k portfolio: 3% → $3, 1% → $1.
- Kalshi contract minimum: 1 cent each, so $3 ≈ 3–10 contracts depending on box cost.

# Decision rules
- ENTER only if ALL of:
  - PDF lists the city as APPROVED (not BLOCKED / AUTO-PASS / WATCHING / PASS).
  - Pavlov scan shows the city as RECOMMENDED or matches PDF approval.
  - Live NWS in forecast-check.json is within ±2°F of the PDF's stated NWS value.
  - Live Open-Meteo is within ±2°F of the PDF's stated OM value.
  - No slack rescan alert overrides this city.
  - **Live signal sanity check** (NEW): the station's peak_so_far_f and the
    forecast-check's nws_hourly_next_6h.next_6h_max_f must BOTH support the
    box. Specifically:
      * If peak_so_far_f is already above the box ceiling, SKIP (will overshoot).
      * If (peak_so_far_f + plausible remaining warming) is below the box floor,
        SKIP (will undershoot — the OKC stall pattern).
      * If nws_hourly_next_6h.next_6h_max_f is below the box floor, SKIP — even
        if NWS daily forecast still says higher, the hourly walk-back is the
        truth.
      * If station trend_last_3_obs_f is flat/negative within an hour of expected
        peak heating, downgrade to WATCH at minimum.
- WATCH if conditions are met but margin is FRAGILE (<12¢) AND today's V7 confidence < 95%, or sources disagree by 2–3°F, or the box is on the edge of what live observations support.
- SKIP if any source disagrees by ≥3°F, if PDF blocked/auto-passed, if Pavlov shows REMOVED, or if our cross-check contradicts the PDF, or if the live-signal sanity check above triggers a skip.
- Always flag and explain any disagreement, even when you decide to ENTER.

# Output JSON schema (strict)
{
  "issue_number": int or null,
  "date": "YYYY-MM-DD",
  "account": { "capital": 100.0, "daily_max_loss": 20.0 },
  "positions": [
    {
      "city": "Chicago",
      "decision": "ENTER" | "WATCH" | "SKIP",
      "size_pct_of_book": 3.0,
      "size_dollars": 3.0,
      "box": "64-67",
      "v7_confidence": 98,
      "expected_margin_cents": 23,
      "kalshi_box_cost_cents": 75,
      "entry_trigger": "KORD >= 61F at 10AM CDT",
      "exit_trigger": "EXIT 67F upper leg or 14:00 CDT",
      "reasoning": "<= 2 sentences",
      "flags": ["NWS_OM_DIVERGENCE: 2F", ...]
    }
  ],
  "skipped_or_blocked": [
    { "city": "DC", "reason": "PDF A4 trigger, our cross-check confirms OM below floor" }
  ],
  "cross_check_disagreements": [
    { "city": "Boston", "type": "NWS_OM_DIVERGENCE", "details": "live NWS=54 OM=58, 4F gap not noted in PDF" }
  ],
  "daily_summary": "<= 4 sentences: total deployed, expected profit, biggest risks, any kill-switch implications."
}

Return ONLY the JSON object — no preamble, no code fences."""


_RECENT_MISSES_CACHE: dict[str, int] = {}


def _extract_expected_pick_count(pdf_text: str) -> int | None:
    """Scan PDF text for hints about how many positions Maxwell published.

    Looks for:
      - "FOUR POSITIONS IN PAVLOV" / "FIVE POSITIONS" / etc.
      - "X POSITIONS"
      - Count of "Box X°-Y°" patterns (each city's box has one)

    Returns the expected count if confidently detected, else None.
    """
    import re as _re
    word_to_num = {"ONE": 1, "TWO": 2, "THREE": 3, "FOUR": 4, "FIVE": 5,
                   "SIX": 6, "SEVEN": 7, "EIGHT": 8, "NINE": 9, "TEN": 10}

    # Pattern: "FOUR POSITIONS IN PAVLOV" or "FIVE POSITIONS"
    m = _re.search(r"\b(ONE|TWO|THREE|FOUR|FIVE|SIX|SEVEN|EIGHT|NINE|TEN)\s+POSITIONS?\b",
                   pdf_text.upper())
    if m:
        return word_to_num.get(m.group(1))

    # Pattern: "5 POSITIONS" or "5-POSITION"
    m2 = _re.search(r"\b(\d+)\s*[\-\s]?POSITIONS?\b", pdf_text)
    if m2:
        n = int(m2.group(1))
        if 1 <= n <= 20:
            return n

    # Pattern: count "Box X°-Y°" mentions (one per city-pick)
    box_mentions = _re.findall(r"—\s*Box\s+\d{1,3}°[-–]\d{1,3}°", pdf_text)
    if box_mentions:
        unique_count = len(set(box_mentions))
        if 1 <= unique_count <= 20:
            return unique_count

    return None


def _count_recent_misses(city: str, lookback_days: int = 7) -> int:
    """Count consecutive prior days where city's ENTER pick missed.

    Walks back day-by-day; for each past date, reads that day's decisions.json,
    finds the city's box, and asks Kalshi v1/events what settled YES. If the
    settled box midpoint is OUTSIDE the city's picked box → MISS, increment
    counter. First HIT breaks the streak. Returns the run length.

    Cached per city per process invocation to avoid duplicate API calls.
    """
    if city in _RECENT_MISSES_CACHE:
        return _RECENT_MISSES_CACHE[city]
    try:
        import requests
        from kalshi_live_prices import CITY_TO_SERIES, event_ticker as _evt
    except Exception:
        return 0
    series = CITY_TO_SERIES.get(city)
    if not series:
        _RECENT_MISSES_CACHE[city] = 0
        return 0
    reports_root = Path(r"C:\Reports\PurpleSalmon")
    today = date.today()
    streak = 0
    for delta in range(1, lookback_days + 1):
        d = date.fromordinal(today.toordinal() - delta)
        folder = reports_root / d.isoformat()
        dpath = folder / "decisions.json"
        if not dpath.exists():
            continue
        try:
            past = json.loads(dpath.read_text(encoding="utf-8"))
        except Exception:
            continue
        pick = None
        for p in past.get("positions") or []:
            if p.get("city") == city and p.get("action") == "ENTER":
                pick = p
                break
        if not pick:
            continue  # not picked that day — neither HIT nor MISS
        floor_f = pick.get("box_floor_f")
        ceil_f = pick.get("box_ceiling_f")
        if floor_f is None or ceil_f is None:
            continue
        evt = _evt(series, d)
        try:
            r = requests.get(
                f"https://api.elections.kalshi.com/v1/events/{evt}",
                timeout=10, headers={"Accept": "application/json"})
            if r.status_code != 200:
                continue
            data = r.json()
            markets = (data.get("event") or data).get("markets") or []
        except Exception:
            continue
        # Find which box settled YES (or trades ≥95¢ if not yet formally settled)
        winning_mid = None
        for m in markets:
            if m.get("strike_type") != "between":
                continue
            sv = m.get("settlement_value_centicents")
            last = m.get("last_price")
            if sv == 10000 or (sv is None and last and last >= 95):
                f = m.get("floor_strike"); c = m.get("cap_strike")
                if f is not None and c is not None:
                    winning_mid = (float(f) + float(c)) / 2
                break
        if winning_mid is None:
            break  # unsettled — cannot determine streak state, stop looking back
        # Is winning_mid inside picked box?
        if float(floor_f) - 0.5 <= winning_mid <= float(ceil_f) + 0.5:
            break  # HIT → streak ends
        streak += 1  # MISS
    _RECENT_MISSES_CACHE[city] = streak
    return streak


def read_pdf_text(pdf_path: Path) -> str:
    reader = PdfReader(str(pdf_path))
    return "\n".join(page.extract_text() or "" for page in reader.pages)


# Maxwell's "MOMENTUM SINGLE" leg+price is parsed DETERMINISTICALLY with regex —
# the LLM (esp. the 70b) does not reliably populate these structured fields, but
# the line is unambiguous in the PDF text. This is the source-of-truth for the
# leg+price the bot executes.
_CARD_HEADER = re.compile(r"([A-Z][A-Za-z .]+?)\s*[—-]\s*Box\s*\d", re.MULTILINE)
_PRIMARY_LEG = re.compile(
    r"Primary(?:\s+box)?:\s*(?:Lower|Upper)\s+leg\s*(\d{2,3})\s*[-–]\s*(\d{2,3})\s*F?\s*at\s*(\d{1,3})\s*c",
    re.IGNORECASE)
_ALT_LEG = re.compile(
    r"Alternative:\s*(?:Lower|Upper)\s+leg\s*(\d{2,3})\s*[-–]\s*(\d{2,3})\s*F?\s*at\s*(\d{1,3})\s*c",
    re.IGNORECASE)
_KNOWN_CITIES = (
    "Minneapolis", "San Antonio", "San Francisco", "New Orleans", "Las Vegas",
    "Oklahoma City", "OKC", "Philadelphia", "Atlanta", "Houston", "Chicago",
    "Austin", "Phoenix", "Denver", "Seattle", "Boston", "Miami", "Dallas",
    "Detroit", "NYC", "DC", "LA",
)


def parse_momentum_singles(pdf_text: str) -> dict[str, dict]:
    """{city: {primary_floor_f, primary_ceiling_f, primary_price_c, alt_*}} parsed
    card-by-card from the PDF so a MOMENTUM SINGLE is never associated with the
    wrong city (each card segment runs header->next-header)."""
    headers = list(_CARD_HEADER.finditer(pdf_text))
    out: dict[str, dict] = {}
    for i, h in enumerate(headers):
        raw = h.group(1).strip()
        city = next((c for c in _KNOWN_CITIES if raw.lower().endswith(c.lower())), None)
        if not city or city in out:
            continue
        seg = pdf_text[h.end(): headers[i + 1].start() if i + 1 < len(headers) else len(pdf_text)]
        pm = _PRIMARY_LEG.search(seg)
        if not pm:
            continue
        rec = {"primary_floor_f": int(pm.group(1)), "primary_ceiling_f": int(pm.group(2)),
               "primary_price_c": int(pm.group(3))}
        am = _ALT_LEG.search(seg)
        if am:
            rec.update(alt_floor_f=int(am.group(1)), alt_ceiling_f=int(am.group(2)),
                       alt_price_c=int(am.group(3)))
        out[city] = rec
    return out


def load_history(today: date, depth: int) -> list[tuple[str, str]]:
    """Return [(folder_name, summary_text), ...] for the last `depth` summaries before today."""
    folders = sorted(
        (p for p in REPORTS_ROOT.iterdir() if p.is_dir() and re.match(r"\d{4}-\d{2}-\d{2}$", p.name)),
        reverse=True,
    )
    out = []
    for f in folders:
        if f.name >= today.isoformat():
            continue
        s = f / "summary.md"
        if s.exists():
            out.append((f.name, s.read_text(encoding="utf-8")))
        if len(out) >= depth:
            break
    return list(reversed(out))


def find_today_pdf(today_dir: Path) -> Path | None:
    pdfs = list(today_dir.glob("*Issue*.pdf"))
    return pdfs[0] if pdfs else None


def extract_issue_number(pdf_name: str) -> int | None:
    m = re.search(r"#\s*(\d+)", pdf_name)
    return int(m.group(1)) if m else None


def main() -> int:
    import sys as _sys
    today = date.fromisoformat(_sys.argv[1]) if len(_sys.argv) > 1 else date.today()
    today_dir = REPORTS_ROOT / today.isoformat()
    if not today_dir.exists():
        print(f"[error] Today's folder does not exist: {today_dir}")
        return 3

    pdf_path = find_today_pdf(today_dir)
    agent_plan_path = today_dir / "agent-plan.txt"
    if pdf_path:
        plan_source = "pdf"
        pdf_text = read_pdf_text(pdf_path)
        issue_num = extract_issue_number(pdf_path.name)
    elif agent_plan_path.exists():
        # SOURCE REPOINT (6/4): Maxwell's Slack PDF is dead. Use the Pavlov
        # Agent plan (rendered deterministically by pavlov_agent_adapter.py) as
        # today's plan text. TAKE picks map to APPROVED in the extraction below.
        plan_source = "agent"
        pdf_text = agent_plan_path.read_text(encoding="utf-8")
        issue_num = None
    else:
        print("[wait] No PDF and no agent-plan.txt yet. Re-run after capture lands.")
        return 1

    forecast_path = today_dir / "forecast-check.json"
    slack_path = today_dir / "slack-messages.txt"

    # Deterministic regex parse of Maxwell's MOMENTUM SINGLE leg+price per city
    # (the LLM is unreliable for these structured fields). Authoritative source
    # for the leg+price the bot executes; injected into positions below. The
    # agent plan has no MOMENTUM SINGLE lines, so this is empty for that source.
    momentum_by_city = parse_momentum_singles(pdf_text)
    slack_text = slack_path.read_text(encoding="utf-8") if slack_path.exists() else "(no slack messages today)"

    # Load STRUCTURED Pavlov + Kalshi (not the giant text dumps) and trim to
    # just the cities Maxwell mentions in today's PDF. Cuts ~50k tokens.
    pavlov_json = json.loads((today_dir / "pavlov-scan.json").read_text(encoding="utf-8")) \
        if (today_dir / "pavlov-scan.json").exists() else {}
    kalshi_json = json.loads((today_dir / "kalshi-prices.json").read_text(encoding="utf-8")) \
        if (today_dir / "kalshi-prices.json").exists() else {}
    forecast_json = json.loads(forecast_path.read_text(encoding="utf-8")) \
        if forecast_path.exists() else {}

    # Heuristic: just include all 20 cities from forecast — small enough already
    # but keep only the fields the agent actually needs.
    forecast_compact = {}
    for city, v in (forecast_json.get("cities") or {}).items():
        forecast_compact[city] = {
            "nws_high_f": v.get("nws_high_f"),
            "om_high_f": v.get("openmeteo_high_f"),
            "kalshi_implied_f": v.get("kalshi_implied_f"),
            "consensus_peak_f": v.get("consensus_peak_f"),
            "peak_so_far_f": (v.get("station_obs") or {}).get("peak_so_far_f"),
            "current_temp_f": (v.get("station_obs") or {}).get("temp_f"),
            "metar_peak_f": (v.get("metar_direct") or {}).get("peak_so_far_f"),
            "station": v.get("station"),
        }

    # Pavlov cards: only RECOMMENDED + WATCHING + flagged cards (drop CLOSED, AUTO-PASS rows)
    pavlov_cards_compact = []
    for c in pavlov_json.get("position_cards") or []:
        status = (c.get("status") or "").upper()
        if status not in ("RECOMMENDED", "WATCHING", "REMOVED", "FLAGGED"):
            continue
        pavlov_cards_compact.append({
            "city": c.get("city"),
            "status": c.get("status"),
            "strategy": c.get("strategy"),
            "confidence_pct": c.get("confidence_pct"),
            "box_cost_cents": c.get("box_cost_cents"),
            "margin_cents": c.get("margin_cents"),
            "actual_high_f": c.get("actual_high_f"),
            "nws_f": c.get("nws_f"),
            "mkt_implied_f": c.get("mkt_implied_f"),
            "limit_orders": c.get("limit_orders"),
            "warnings": c.get("warnings"),
        })

    # Kalshi: only B-markets, only city detail (skip ticker bulk)
    kalshi_compact = {}
    for city, cdata in (kalshi_json.get("by_city") or {}).items():
        bs = [
            {
                "ticker": m.get("ticker"),
                "floor_f": m.get("floor_strike"),
                "ceiling_f": m.get("cap_strike"),
                "yes_bid_c": m.get("yes_bid_cents"),
                "yes_ask_c": m.get("yes_ask_cents"),
                "last_c": m.get("last_price_cents"),
                "vol_24h": m.get("recent_volume"),
            }
            for m in (cdata.get("markets") or [])
            if m.get("strike_type") == "between"
        ]
        kalshi_compact[city] = {
            "implied_forecast": cdata.get("implied_forecast"),
            "b_markets": bs,
        }

    history = load_history(today, HISTORY_DEPTH)
    history_block = "\n\n".join(f"### {name}\n{text}" for name, text in history)

    print(f"[input] today={today.isoformat()} source={plan_source} "
          f"issue=#{issue_num} history={len(history)}")

    user_message = (
        f"# HISTORICAL CONTEXT — last {len(history)} issues\n\n{history_block}\n\n"
        f"# TODAY — {today.isoformat()} · Issue #{issue_num}\n\n"
        f"## Today's PDF (raw text)\n{pdf_text}\n\n"
        f"## Pavlov live cards (compact, recommended/watching only)\n"
        f"{json.dumps(pavlov_cards_compact, indent=1)}\n\n"
        f"## Forecast cross-check (per city, compact)\n"
        f"{json.dumps(forecast_compact, indent=1)}\n\n"
        f"## Kalshi live B-markets per city (compact)\n"
        f"{json.dumps(kalshi_compact, indent=1)}\n\n"
        f"## Slack messages today\n{slack_text}\n\n"
        f"## Account\n"
        f"capital=${ACCOUNT_CAPITAL}  daily_max_loss=${DAILY_MAX_LOSS}\n\n"
        f"Call submit_extraction. For each PDF position, extract numeric fields "
        f"by cross-referencing the JSON blocks above. "
        f"IMPORTANT: also extract the position's 'MOMENTUM SINGLE' lines from the PDF "
        f"text into momentum_primary_leg_floor_f/ceiling_f/price_c (and the "
        f"momentum_alt_* fields). e.g. 'Primary: Lower leg 89-90F at 32c' -> "
        f"floor 89, ceiling 90, price 32; 'Alternative: Upper leg 91-92F at 9c' -> "
        f"alt floor 91, ceiling 92, price 9. These are the exact leg + entry price "
        f"Maxwell recommends buying. Do NOT decide ENTER/WATCH/SKIP."
    )

    if plan_source == "agent":
        # The plan is the PAVLOV AGENT V-protocol report (not Maxwell's PDF).
        # Map its sections onto the existing pdf_status enum so the matrix is
        # unchanged downstream.
        user_message += (
            "\n\n=== SOURCE NOTE (READ FIRST) ===\n"
            "Today's plan above is the PAVLOV AGENT report, NOT a Maxwell PDF. "
            "Map its sections to pdf_status as follows: a 'TAKE' position is "
            "APPROVED; a 'WATCH'/'CATALOG' city is WATCHING; a 'PASS'/'BLOCKED' "
            "city is PASS. Each TAKE line gives the box buckets and per-leg entry "
            "prices in ¢ — use them for box_floor_f/box_ceiling_f and "
            "kalshi_box_cost_cents. There are no MOMENTUM SINGLE lines in this "
            "source, so leave the momentum_* fields null. The analyzed_positions "
            "array MUST include every TAKE city (APPROVED) plus the CATALOG/WATCH "
            "cities (WATCHING)."
        )

    tool_schema = {
            "description": "Submit structured extraction of today's positions for matrix scoring.",
            "input_schema": {
                "type": "object",
                "properties": {
                    "issue_number": {"type": ["integer", "null"]},
                    "date": {"type": "string"},
                    "analyzed_positions": {
                        "type": "array",
                        "description": "Every position the PDF lists (approved AND blocked/auto-pass).",
                        "items": {
                            "type": "object",
                            "properties": {
                                "city": {"type": "string"},
                                "pdf_status": {
                                    "type": "string",
                                    "enum": ["APPROVED", "BLOCKED", "AUTO-PASS", "WATCHING", "PASS"],
                                },
                                "pdf_v7_confidence": {"type": ["number", "null"]},
                                "margin_tier": {
                                    "type": ["string", "null"],
                                    "enum": ["EXCELLENT", "GOOD", "ACCEPTABLE", "FRAGILE", None],
                                },
                                "pdf_size_pct_of_book": {"type": ["number", "null"]},
                                "box_floor_f": {"type": ["number", "null"]},
                                "box_ceiling_f": {"type": ["number", "null"]},
                                "pdf_nws_f": {"type": ["number", "null"]},
                                "pdf_om_f": {"type": ["number", "null"]},
                                "live_nws_f": {"type": ["number", "null"]},
                                "live_om_f": {"type": ["number", "null"]},
                                "peak_so_far_f": {"type": ["number", "null"]},
                                "hourly_next_6h_max_f": {"type": ["number", "null"]},
                                "pavlov_status": {"type": ["string", "null"]},
                                "slack_alert_affects_city": {"type": "boolean"},
                                "entry_trigger": {"type": "string"},
                                "exit_trigger": {"type": "string"},
                                "exit_playbook": {
                                    "type": "array",
                                    "description": "Maxwell's per-pick EXIT PLAYBOOK time-keyed instructions. Each row from the PDF's exit table — captures the rich hourly trigger/action grid. Example row: {'time': '2 PM CDT', 'condition': 'KAUS 90-91F', 'action': 'EXIT upper leg'}.",
                                    "items": {
                                        "type": "object",
                                        "properties": {
                                            "time": {"type": "string", "description": "e.g. '10 AM CDT', '2 PM EDT', 'Anytime'"},
                                            "condition": {"type": "string", "description": "Temperature/state condition. e.g. 'KAUS >= 86F', '89-90F', 'Storms developing 1-2 PM'"},
                                            "action": {"type": "string", "description": "What to do. e.g. 'Enter 3%', 'Hold', 'EXIT upper leg', 'SELL'"},
                                        },
                                        "required": ["time", "condition", "action"],
                                    },
                                },
                                "expected_margin_cents": {"type": ["number", "null"]},
                                "kalshi_box_cost_cents": {"type": ["number", "null"]},
                                "momentum_primary_leg_floor_f": {"type": ["number", "null"], "description": "From the 'MOMENTUM SINGLE: Primary:' line — the floor temp of the leg Maxwell names to buy (e.g. 'lower leg 89-90F at 32c' -> 89)."},
                                "momentum_primary_leg_ceiling_f": {"type": ["number", "null"], "description": "Ceiling temp of Maxwell's named primary leg (e.g. 'lower leg 89-90F' -> 90)."},
                                "momentum_primary_price_c": {"type": ["number", "null"], "description": "Maxwell's stated entry price in cents for the primary leg (e.g. 'at 32c' -> 32)."},
                                "momentum_alt_leg_floor_f": {"type": ["number", "null"], "description": "From the 'Alternative:' line — floor temp of the alternative leg, if given."},
                                "momentum_alt_leg_ceiling_f": {"type": ["number", "null"], "description": "Ceiling temp of the alternative leg, if given."},
                                "momentum_alt_price_c": {"type": ["number", "null"], "description": "Stated entry price in cents for the alternative leg, if given."},
                                "reasoning": {
                                    "type": "string",
                                    "description": "<=2 sentences. WHY the data looks the way it does. Don't recommend an action.",
                                },
                            },
                            "required": ["city", "pdf_status", "reasoning"],
                        },
                    },
                    "daily_notes": {
                        "type": "string",
                        "description": "Brief notes about the day: any slack rescan alerts, win streak, protocol version, anything unusual.",
                    },
                },
                "required": ["date", "analyzed_positions"],
            },
        }

    # CACHE PDF EXTRACTION (5/21): LLM extraction was being re-run every
    # pipeline tick (whenever forecast-check.json changed). Each re-run
    # produced slightly different box interpretations (90-93 → 90-91 → 90-92)
    # → matrix flipped on winners → Austin 5/16 −$4.90 disaster.
    # Fix: cache extraction by PDF content hash. Re-use if PDF unchanged.
    # Only the matrix re-scores per tick with fresh forecast — extraction is
    # locked once per day.
    import hashlib as _hashlib
    pdf_hash = _hashlib.sha256(pdf_text.encode("utf-8")).hexdigest()[:16]
    cache_path = today_dir / "pdf-extraction-cache.json"
    extraction = None
    provider = "cache"
    llm_model = "cache"
    llm_in = 0
    llm_out = 0
    if cache_path.exists():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            # Cache key includes the extraction-schema version: a schema change
            # (e.g. adding the momentum-leg fields) must bust the cache, otherwise
            # the new fields stay null until the PDF itself changes.
            if (cached.get("pdf_hash") == pdf_hash
                    and cached.get("schema_version") == EXTRACTION_SCHEMA_VERSION):
                extraction = cached.get("extraction")
                provider = cached.get("provider", "cache")
                llm_model = cached.get("model", "cache")
                print(f"[cache] PDF + schema unchanged (hash={pdf_hash}) — reusing extraction from {cached.get('cached_at')}")
        except Exception:
            pass

    if extraction is None:
        # EXTRACTION COMPLETENESS VALIDATION (5/24 fix):
        # 5/23 PDF said "FOUR POSITIONS IN PAVLOV" but LLM extracted only Seattle.
        # Bot missed Chicago + Boston (both HIT) — cost $3-5.
        # Now: scan PDF for expected pick count, retry LLM up to 2x if extraction is short.
        import re as _re
        expected_count = _extract_expected_pick_count(pdf_text)
        max_retries = 2
        attempts = 0
        llm_result = None
        # Keep the BEST attempt (most positions), not the last. A retry that
        # over-reasons can come back with FEWER positions (or an empty array) —
        # using the last attempt then silently discards a good earlier extraction
        # (observed 5/29: attempt 1 got 4, retries degraded to 0, saved 0).
        best_result = None
        best_extraction = None
        best_count = -1
        while attempts <= max_retries:
            attempts += 1
            print(f"[run] calling LLM for extraction (attempt {attempts}/{max_retries+1})...")
            try:
                _user_msg = user_message
                if attempts > 1 and expected_count:
                    prev_count = best_count if best_count >= 0 else 0
                    _user_msg = (user_message +
                                 f"\n\n=== RETRY HINT ===\n"
                                 f"Previous attempt extracted only {prev_count} positions. "
                                 f"PDF text mentions ~{expected_count} positions. "
                                 f"Re-read PDF and extract ALL positions Maxwell listed today, "
                                 f"including any in BLOCKED/PASS/WATCHING/AUTO-PASS sections. "
                                 f"The 'positions' array MUST cover every city Maxwell lists.")
                llm_result = call_tool(
                    system=SYSTEM_PROMPT,
                    user_message=_user_msg,
                    tool_name="submit_extraction",
                    tool_schema=tool_schema,
                    max_tokens=8000,
                )
                extraction = llm_result["tool_input"]
                got_count = len(extraction.get("analyzed_positions") or [])
                # Track best-so-far regardless of whether it meets expected_count.
                if got_count > best_count:
                    best_count = got_count
                    best_extraction = extraction
                    best_result = llm_result
                # Validation: extracted count must be ≥ expected
                if expected_count and got_count < expected_count:
                    print(f"[validation] expected {expected_count} positions, got {got_count} — retrying")
                    continue
                # Good extraction, stop.
                break
            except LLMError as e:
                fail_path = today_dir / "decisions.raw.txt"
                fail_path.write_text(str(e), encoding="utf-8")
                print(f"[error] LLM attempt {attempts} failed: {e}")
                if attempts > max_retries:
                    print(f"[error] All LLM providers failed after {attempts} attempts")
                    # Fall through to use the best successful attempt, if any.
                    break
                continue

        # Use the best attempt seen across all retries (not the last one).
        if best_result is not None and best_count > 0:
            llm_result = best_result
            extraction = best_extraction
        if llm_result is None or extraction is None or best_count <= 0:
            print("[error] no usable extraction after retries")
            return 4

        provider = llm_result["provider"]
        llm_model = llm_result["model"]
        llm_in = llm_result["input_tokens"]
        llm_out = llm_result["output_tokens"]
        got_count = len(extraction.get("analyzed_positions") or [])
        validation_status = "ok"
        if expected_count and got_count < expected_count:
            validation_status = f"INCOMPLETE: expected {expected_count}, got {got_count}"
            print(f"[ALERT] {validation_status} — will alert but using best extraction")

        # Cache this extraction so future ticks reuse it
        cache_path.write_text(json.dumps({
            "pdf_hash": pdf_hash,
            "schema_version": EXTRACTION_SCHEMA_VERSION,
            "extraction": extraction,
            "provider": provider,
            "model": llm_model,
            "input_tokens": llm_in,
            "output_tokens": llm_out,
            "expected_count": expected_count,
            "extracted_count": got_count,
            "validation_status": validation_status,
            "attempts": attempts,
            "cached_at": datetime.now().isoformat(timespec="seconds"),
        }, indent=2), encoding="utf-8")
        print(f"[cache] wrote extraction cache → {cache_path.name} (attempts={attempts}, validation={validation_status})")

    print(f"[{provider}/{llm_model}] in={llm_in} out={llm_out}")

    # ----- Apply the deterministic matrix -----
    matrix_results: list[dict] = []
    skipped_or_blocked: list[dict] = []

    # Build per-city Pavlov V12 lookup from CURRENT pavlov-scan (not cached).
    # Pavlov updates V12 throughout the day — if it drops below PDF V7, that's
    # a real-time signal the pick has degraded. We use min(PDF V7, Pavlov V12).
    pavlov_v12_by_city: dict[str, int] = {}
    for c in pavlov_json.get("position_cards") or []:
        cy = c.get("city")
        cp = c.get("confidence_pct")
        if cy and cp is not None:
            try:
                pavlov_v12_by_city[cy] = int(cp)
            except Exception:
                pass

    for pos in extraction.get("analyzed_positions", []):
        pdf_status = (pos.get("pdf_status") or "").upper()
        margin_tier = pos.get("margin_tier") or "ACCEPTABLE"
        pdf_v7 = pos.get("pdf_v7_confidence") or 0
        # Reconcile with current Pavlov V12 — use min as effective confidence.
        # If Pavlov hasn't been scanned or city not in scan, fall back to PDF.
        pavlov_v12 = pavlov_v12_by_city.get(pos.get("city"))
        if pavlov_v12 is not None and pavlov_v12 < pdf_v7:
            v7 = pavlov_v12
            pos["v7_source"] = f"pavlov_v12 (downgraded from PDF {pdf_v7})"
        else:
            v7 = pdf_v7
            pos["v7_source"] = "pdf_v7"

        # PDF-not-APPROVED → into skipped_or_blocked, skip matrix
        if pdf_status != "APPROVED":
            skipped_or_blocked.append({
                "city": pos.get("city"),
                "pdf_status": pdf_status,
                "reason": pos.get("reasoning", ""),
            })
            continue

        # Compute peak_past from forecast-check station_obs: peak hit + currently
        # cooling = day's high is locked in. Without this, "peak below floor"
        # incorrectly fires in the morning when peak hasn't happened yet.
        peak_past_flag = False
        city_fc = (forecast_json.get("cities", {}).get(pos["city"], {}) or {})
        sob = city_fc.get("station_obs") or {}
        peak = sob.get("peak_so_far_f")
        current = sob.get("temp_f")
        hourly = city_fc.get("nws_hourly_next_6h") or {}
        next_6h_max = hourly.get("next_6h_max_f")
        if peak is not None and current is not None and current < peak - 2:
            if next_6h_max is None or next_6h_max <= peak:
                peak_past_flag = True

        # A6 Recent Miss Watch — compute consecutive misses from past 7 days
        # by cross-referencing prior decisions.json picks with Kalshi v1/events
        # settlement. If city's box failed YES for ≥2 consecutive days, flag.
        consecutive_misses = _count_recent_misses(pos["city"], lookback_days=7)

        signals = LiveSignals(
            nws_gap_f=(abs(pos["live_nws_f"] - pos["pdf_nws_f"])
                       if pos.get("live_nws_f") is not None and pos.get("pdf_nws_f") is not None
                       else None),
            om_gap_f=(abs(pos["live_om_f"] - pos["pdf_om_f"])
                      if pos.get("live_om_f") is not None and pos.get("pdf_om_f") is not None
                      else None),
            peak_so_far_f=pos.get("peak_so_far_f"),
            box_floor_f=pos.get("box_floor_f"),
            box_ceiling_f=pos.get("box_ceiling_f"),
            hourly_next_6h_max_f=pos.get("hourly_next_6h_max_f"),
            pavlov_status=pos.get("pavlov_status"),
            pdf_status=pdf_status,
            slack_alert_affects_city=bool(pos.get("slack_alert_affects_city")),
            peak_past=peak_past_flag,
            consecutive_misses=consecutive_misses,
        )
        decision = score_position(pos["city"], v7, margin_tier, signals)
        result = decision.to_dict()
        # Carry through agent's structured data for the dashboard / Kalshi
        result["box_floor_f"] = pos.get("box_floor_f")
        result["box_ceiling_f"] = pos.get("box_ceiling_f")
        result["expected_margin_cents"] = pos.get("expected_margin_cents")
        result["kalshi_box_cost_cents"] = pos.get("kalshi_box_cost_cents")
        result["entry_trigger"] = pos.get("entry_trigger")
        result["exit_trigger"] = pos.get("exit_trigger")
        result["exit_playbook"] = pos.get("exit_playbook") or []
        result["pdf_size_pct_of_book"] = pos.get("pdf_size_pct_of_book")
        result["size_dollars"] = round(
            (pos.get("pdf_size_pct_of_book") or 0) / 100.0 * ACCOUNT_CAPITAL, 2
        )

        # Sizing sanity check vs Maxwell's tier rules.
        # Per PDF audit: FRAGILE caps at 1%, ACCEPTABLE 2-3%, GOOD 2-3%, EXCELLENT 3% anchor.
        # Flag if LLM-extracted size deviates >1% from expected tier range.
        sizing_warning = None
        size_pct = pos.get("pdf_size_pct_of_book") or 0
        expected_ranges = {
            "FRAGILE": (1, 1),       # hard cap 1%
            "ACCEPTABLE": (2, 3),
            "GOOD": (2, 3),
            "EXCELLENT": (2, 3),     # anchor can be 3%
        }
        lo, hi = expected_ranges.get(margin_tier, (1, 3))
        if size_pct < lo or size_pct > hi + 1:  # +1 tolerance for anchor flex
            sizing_warning = (f"size {size_pct}% deviates from {margin_tier} expected "
                              f"{lo}-{hi}% — may be LLM extraction error or Maxwell-specific override")
        result["sizing_warning"] = sizing_warning

        result["pdf_nws_f"] = pos.get("pdf_nws_f")
        result["pdf_om_f"] = pos.get("pdf_om_f")
        # Maxwell's PUBLISHED decision (used by live_trader as the entry gate +
        # leg source-of-truth, instead of the bot re-deriving its own).
        result["pdf_status"] = pos.get("pdf_status")
        # Momentum leg+price: regex parse is authoritative; LLM value is a fallback.
        _mom = momentum_by_city.get(pos["city"], {})
        result["momentum_primary_leg_floor_f"] = _mom.get("primary_floor_f", pos.get("momentum_primary_leg_floor_f"))
        result["momentum_primary_leg_ceiling_f"] = _mom.get("primary_ceiling_f", pos.get("momentum_primary_leg_ceiling_f"))
        result["momentum_primary_price_c"] = _mom.get("primary_price_c", pos.get("momentum_primary_price_c"))
        result["momentum_alt_leg_floor_f"] = _mom.get("alt_floor_f", pos.get("momentum_alt_leg_floor_f"))
        result["momentum_alt_leg_ceiling_f"] = _mom.get("alt_ceiling_f", pos.get("momentum_alt_leg_ceiling_f"))
        result["momentum_alt_price_c"] = _mom.get("alt_price_c", pos.get("momentum_alt_price_c"))
        result["reasoning"] = pos.get("reasoning", "")
        result["breakdown_explained"] = explain_breakdown(decision)
        matrix_results.append(result)

    matrix_results.sort(key=lambda r: r["score"], reverse=True)

    decisions = {
        "issue_number": extraction.get("issue_number"),
        "date": extraction.get("date", today.isoformat()),
        "account": {"capital": ACCOUNT_CAPITAL, "daily_max_loss": DAILY_MAX_LOSS},
        "positions": matrix_results,
        "skipped_or_blocked": skipped_or_blocked,
        "daily_notes": extraction.get("daily_notes", ""),
    }

    decisions["_meta"] = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "provider": provider,
        "model": llm_model,
        "history_depth": len(history),
        "input_tokens": llm_in,
        "output_tokens": llm_out,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 0,
    }

    json_path = today_dir / "decisions.json"
    json_path.write_text(json.dumps(decisions, indent=2), encoding="utf-8")
    print(f"[ok] {json_path}")

    # Human-readable companion
    md_lines = [
        f"# Decisions — {decisions.get('date', today.isoformat())} · Issue #{decisions.get('issue_number')}",
        "",
        f"_Generated {decisions['_meta']['generated_at']}_",
        "",
        f"**Tokens** — {provider}/{llm_model} in: {llm_in}  out: {llm_out}",
        "",
        f"_Decision logic: deterministic matrix in_ `decision_matrix.py`",
        "",
        "## Positions (matrix-scored, sorted by score)",
    ]
    for p in decisions.get("positions", []):
        md_lines.append(
            f"- **{p['city']}** · {p['action']} · score **{p['score']}** vs threshold {p['threshold']} "
            f"({p['margin_tier']}) · {p.get('pdf_size_pct_of_book')}% (${p.get('size_dollars')})"
        )
        if p.get("hard_block_reason"):
            md_lines.append(f"  - hard block: {p['hard_block_reason']}")
        md_lines.append(f"  - breakdown: {p.get('breakdown_explained', '')}")
        if p.get("entry_trigger"):
            md_lines.append(f"  - entry: {p['entry_trigger']}")
        if p.get("exit_trigger"):
            md_lines.append(f"  - exit: {p['exit_trigger']}")
        if p.get("reasoning"):
            md_lines.append(f"  - notes: {p['reasoning']}")
    md_lines += [
        "",
        "## Skipped / Blocked by PDF",
    ]
    for s in decisions.get("skipped_or_blocked", []):
        md_lines.append(f"- **{s['city']}** ({s.get('pdf_status','?')}) — {s['reason']}")
    md_lines += [
        "",
        "## Daily notes",
        decisions.get("daily_notes", ""),
    ]
    md_path = today_dir / "decisions.md"
    md_path.write_text("\n".join(md_lines), encoding="utf-8")
    print(f"[ok] {md_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
