"""
maxwell_updates.py

Reads today's Slack messages from Maxwell and extracts ANY mid-day overrides
(rescan calls, box revisions, skip-this-city, OM-updated-to-X warnings).

Outputs:
  C:\\Reports\\PurpleSalmon\\<today>\\maxwell-overrides.json

Schema:
  {
    "captured_at": "...",
    "messages_seen": int,
    "global_alerts": ["rescan in 30 min", ...],
    "per_city": {
       "Phoenix": [{"ts": "...", "type": "SKIP", "reason": "KPHX malfunctioning"}],
       ...
    }
  }

The live_trader / paper_watcher consult this file BEFORE placing orders:
  - any per_city SKIP override → don't enter that city
  - any global PAUSE alert → don't enter anything for the next N min
"""

import json
import os
import re
import sys
from datetime import date, datetime
from pathlib import Path

from llm_client import call_tool, LLMError

REPORTS_ROOT = Path(r"C:\Reports\PurpleSalmon")

SYSTEM = """You read mid-day Slack messages from Maxwell Wojcik (the publisher
of the Purple Salmon Report) to detect any trading-relevant updates AFTER
the morning PDF was already published.

For each NEW message (not the routine morning "here's the report" post),
extract structured updates. Capture EVERYTHING actionable plus informational
context.

# Actionable overrides (existing)
  - "Rescan in 30 min" / "expect a rescan at X" → global PAUSE_TRADING
  - "Skip [city]" / "remove [city]" → per-city SKIP
  - "[city] box revised to X-Y" → per-city BOX_CHANGE (set new_box_floor/ceiling)
  - "OM updated for [city] to N" → per-city DATA_UPDATE
  - "Take profit on [city]" / "exit [city] now" → per-city EXIT_NOW
  - "All clear" → global ALL_CLEAR
  - Protocol changes ("V13 active", "new rule A8") → global PROTOCOL_UPDATE
  - Strategy commentary ("anchoring strategy tonight", "going lower-leg heavy") → STRATEGY_NOTE

# Per-city updates (NEW 5/21)
  - "[city] V12 now N%" / "upgrading [city] to 95%" → CONFIDENCE_UP (set new_v12_pct)
  - "[city] downgraded to FRAGILE" / "[city] confidence dropping" → CONFIDENCE_DOWN
  - "[city] needs N°F by noon" / "new entry trigger [city]" → TRIGGER_UPDATE
  - "[city] just hit!" / "[city] confirmed YES" → HIT_CONFIRM
  - "[city] missed under" / "[city] won't hit" → MISS_CONFIRM
  - "[city] looking strong" / "[city] on track" → INFO (general positive)
  - Anything specific to a city that isn't an override → INFO

# Informational observations (NEW 5/21)
  - "Storm developing in TX" → topic: storm_alert, affects: TX cities
  - "Cloud cover thicker than expected" → topic: cloud_cover
  - "Wind shifted SW" → topic: wind_shift
  - "Sun finally broke through" → topic: sun_emerge
  - General context Maxwell shares mid-day — capture even if not actionable

Be conservative on overrides (actionable). Be generous on informational
observations (context for understanding price moves and validating bot's
decisions later).

The morning routine post ("Morning all, here's today's report ...") is NOT
an override; skip it.

Call submit_overrides with a structured payload."""


def main() -> int:
    today_dir = REPORTS_ROOT / date.today().isoformat()
    today_dir.mkdir(parents=True, exist_ok=True)
    slack_path = today_dir / "slack-messages.txt"
    if not slack_path.exists():
        out = {"captured_at": datetime.now().isoformat(timespec="seconds"),
               "messages_seen": 0, "global_alerts": [], "per_city": {}}
        (today_dir / "maxwell-overrides.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
        print("[ok] no slack messages today")
        return 0

    text = slack_path.read_text(encoding="utf-8")
    if not text.strip():
        out = {"captured_at": datetime.now().isoformat(timespec="seconds"),
               "messages_seen": 0, "global_alerts": [], "per_city": {}}
        (today_dir / "maxwell-overrides.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
        print("[ok] empty slack file")
        return 0

    tool_schema = {
        "description": "Submit any per-city or global overrides detected in Maxwell's mid-day messages.",
        "input_schema": {
            "type": "object",
            "properties": {
                "messages_seen": {"type": "integer"},
                "global_alerts": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "ts": {"type": "string"},
                            "type": {"type": "string",
                                     "enum": ["PAUSE_TRADING", "RESCAN_INCOMING", "ALL_CLEAR",
                                              "PROTOCOL_UPDATE", "STRATEGY_NOTE", "OTHER"]},
                            "message_excerpt": {"type": "string"},
                            "until_ts_estimate": {"type": ["string", "null"]},
                        },
                        "required": ["ts", "type", "message_excerpt"],
                    },
                },
                "per_city": {
                    "type": "object",
                    "additionalProperties": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "ts": {"type": "string"},
                                "type": {"type": "string",
                                         "enum": ["SKIP", "BOX_CHANGE", "DATA_UPDATE", "EXIT_NOW",
                                                  "CONFIDENCE_UP", "CONFIDENCE_DOWN",
                                                  "TRIGGER_UPDATE", "HIT_CONFIRM", "MISS_CONFIRM",
                                                  "INFO", "OTHER"]},
                                "new_box_floor_f": {"type": ["number", "null"]},
                                "new_box_ceiling_f": {"type": ["number", "null"]},
                                "new_v12_pct": {"type": ["number", "null"],
                                                "description": "If Maxwell mentions an updated V12 confidence %"},
                                "reason": {"type": "string"},
                                "message_excerpt": {"type": "string"},
                            },
                            "required": ["ts", "type", "reason"],
                        },
                    },
                },
                "informational_observations": {
                    "type": "array",
                    "description": "Maxwell's general observations/commentary mid-day that aren't actionable overrides but provide context. E.g. 'storm developing in TX', 'cloud cover heavier than expected', 'sun finally broke through Seattle'. Useful for understanding why prices move.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "ts": {"type": "string"},
                            "topic": {"type": "string",
                                      "description": "e.g. 'storm_alert', 'cloud_cover', 'wind_shift', 'sun_emerge', 'general'"},
                            "affects_cities": {"type": "array", "items": {"type": "string"}},
                            "message_excerpt": {"type": "string"},
                        },
                        "required": ["ts", "topic", "message_excerpt"],
                    },
                },
            },
            "required": ["messages_seen", "global_alerts", "per_city"],
        },
    }

    try:
        result = call_tool(
            system=SYSTEM,
            user_message=f"Today's slack messages from #purple-salmon-weather:\n\n{text}\n\nCall submit_overrides.",
            tool_name="submit_overrides",
            tool_schema=tool_schema,
            max_tokens=3000,
        )
        extracted = result["tool_input"]
        print(f"[{result['provider']}/{result['model']}] in={result['input_tokens']} out={result['output_tokens']}")
    except (LLMError, Exception) as e:
        out = {
            "captured_at": datetime.now().isoformat(timespec="seconds"),
            "messages_seen": text.count("Maxwell"),
            "global_alerts": [],
            "per_city": {},
            "error": str(e)[:200],
        }
        (today_dir / "maxwell-overrides.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
        print(f"[warn] All LLM providers failed; wrote empty overrides")
        return 0

    extracted["captured_at"] = datetime.now().isoformat(timespec="seconds")
    out_path = today_dir / "maxwell-overrides.json"
    out_path.write_text(json.dumps(extracted, indent=2), encoding="utf-8")

    # Append structured snapshot to maxwell-overrides.jsonl for backtest replay.
    # Each LLM-detected override gets one line so we can replay slack-driven
    # actions deterministically (e.g., when Maxwell said EXIT NOW for Atlanta).
    hist_path = today_dir / "maxwell-overrides.jsonl"
    captured = extracted["captured_at"]
    rows: list[dict] = []
    for alert in extracted.get("global_alerts") or []:
        rows.append({
            "ts": captured,
            "scope": "global",
            "type": alert.get("type"),
            "message_excerpt": (alert.get("message_excerpt") or "")[:200],
        })
    for city, overrides in (extracted.get("per_city") or {}).items():
        for ov in overrides:
            rows.append({
                "ts": captured,
                "scope": "city",
                "city": city,
                "type": ov.get("type"),
                "new_v12_pct": ov.get("new_v12_pct"),
                "new_box_floor_f": ov.get("new_box_floor_f"),
                "new_box_ceiling_f": ov.get("new_box_ceiling_f"),
                "reason": (ov.get("reason") or "")[:200],
                "message_excerpt": (ov.get("message_excerpt") or "")[:200],
            })
    # Informational observations (new 5/21) — broader context that doesn't drive overrides
    for obs in extracted.get("informational_observations") or []:
        rows.append({
            "ts": captured,
            "scope": "info",
            "type": "INFO",
            "topic": obs.get("topic"),
            "affects_cities": obs.get("affects_cities") or [],
            "message_excerpt": (obs.get("message_excerpt") or "")[:200],
        })
    if rows:
        with hist_path.open("a", encoding="utf-8") as hf:
            for r in rows:
                hf.write(json.dumps(r) + "\n")

    n_global = len(extracted.get("global_alerts") or [])
    n_city = sum(len(v) for v in (extracted.get("per_city") or {}).values())
    print(f"[ok] {out_path} — {n_global} global alerts, {n_city} per-city overrides "
          f"from {extracted.get('messages_seen', 0)} messages")
    if rows:
        print(f"[ok] Appended {len(rows)} override rows to {hist_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
