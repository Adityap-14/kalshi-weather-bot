"""
dashboard_generator.py

Renders C:\\Reports\\PurpleSalmon\\dashboard.html from today's pipeline outputs.
Static HTML, auto-refreshes every 60s. Open the file in any browser.

No server, no infrastructure. Pipeline regenerates this each run.
"""

import html
import json
import re
import sys
from datetime import date, datetime
from pathlib import Path

REPORTS_ROOT = Path(r"C:\Reports\PurpleSalmon")
OUT_PATH = REPORTS_ROOT / "dashboard.html"
PIPELINE_LOG = Path(r"C:\Reports\pipeline.log")
SLACK_LOG = Path(r"C:\Reports\slack_grabber.log")


def safe_read(p: Path) -> str:
    if not p.exists():
        return ""
    try:
        return p.read_text(encoding="utf-8")
    except Exception:
        return ""


def load_json(p: Path) -> dict:
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def signal_color(decision: str) -> str:
    return {
        "ENTER": "#2ecc71",
        "WATCH": "#f39c12",
        "SKIP": "#e74c3c",
        "HARD_BLOCK": "#9b1a1a",
    }.get(decision, "#7f8c8d")


def render_position_card(p: dict) -> str:
    action = p.get("action") or p.get("decision") or "?"
    color = signal_color(action)
    breakdown_items = p.get("breakdown") or []
    breakdown_html = "".join(
        f'<span class="flag">{html.escape(b.get("label",""))}: {b.get("delta",0):+}</span>'
        for b in breakdown_items[1:]  # skip the base line
    )
    box_str = "—"
    if p.get("box_floor_f") is not None and p.get("box_ceiling_f") is not None:
        box_str = f"{p['box_floor_f']:.0f}-{p['box_ceiling_f']:.0f}°F"
    score_str = f"{p.get('score', 0):.0f} vs {p.get('threshold', 0)}"
    return f"""
    <div class="card" style="border-left: 6px solid {color};">
      <div class="row top">
        <div class="city">{html.escape(p.get('city', '?'))}</div>
        <div class="badge" style="background:{color};">{html.escape(action)}</div>
        <div class="score">{score_str}</div>
      </div>
      <div class="row meta">
        <span>box <b>{html.escape(box_str)}</b></span>
        <span>size <b>{p.get('pdf_size_pct_of_book', 0)}% (${p.get('size_dollars', 0)})</b></span>
        <span>V7 <b>{p.get('pdf_v7_confidence') or '—'}%</b></span>
        <span>tier <b>{p.get('margin_tier') or '—'}</b></span>
      </div>
      {'<div class="hard-block">' + html.escape(p['hard_block_reason']) + '</div>' if p.get('hard_block_reason') else ''}
      <div class="trigger">entry: {html.escape(p.get('entry_trigger') or '—')}</div>
      <div class="trigger">exit:  {html.escape(p.get('exit_trigger') or '—')}</div>
      <div class="reason">{html.escape(p.get('reasoning') or '')}</div>
      <div class="flags">{breakdown_html}</div>
    </div>
    """


def render_cross_check(forecast: dict, decisions: dict) -> str:
    rows = []
    for city, v in (forecast.get("cities") or {}).items():
        nws = (v.get("station_obs") or {}).get("peak_so_far_f")
        metar = (v.get("metar_direct") or {}).get("peak_so_far_f")
        om = v.get("openmeteo_high_f")
        kal = v.get("kalshi_implied_f")
        cons = v.get("consensus_peak_f") or {}
        med = cons.get("median_f")
        spread = cons.get("spread_f")
        if spread is None:
            cls = ""
        elif spread <= 1:
            cls = "ok"
        elif spread <= 3:
            cls = "warn"
        else:
            cls = "bad"
        rows.append(
            f"<tr class='{cls}'><td>{html.escape(city)}</td>"
            f"<td>{nws if nws is not None else '—'}</td>"
            f"<td>{metar if metar is not None else '—'}</td>"
            f"<td>{om if om is not None else '—'}</td>"
            f"<td>{kal if kal is not None else '—'}</td>"
            f"<td><b>{med if med is not None else '—'}</b></td>"
            f"<td>{spread if spread is not None else '—'}°F</td>"
            f"<td>{html.escape(v.get('station', ''))}</td></tr>"
        )
    return (
        "<table class='xc'><thead><tr><th>City</th>"
        "<th>NWS</th><th>METAR</th><th>OM</th><th>Kalshi</th>"
        "<th>Median</th><th>Spread</th><th>Station</th></tr></thead><tbody>"
        + "".join(rows) + "</tbody></table>"
    )


def render_history(decisions_dir: Path) -> str:
    files = sorted(decisions_dir.glob("decisions-*.json"))
    if not files:
        return "<p class='muted'>No prior versions today.</p>"
    items = []
    for f in files:
        d = load_json(f)
        positions = d.get("positions", [])
        def _act(p):
            return p.get("action") or p.get("decision")
        enters = sum(1 for p in positions if _act(p) == "ENTER")
        watches = sum(1 for p in positions if _act(p) == "WATCH")
        skips = sum(1 for p in positions if _act(p) in ("SKIP", "HARD_BLOCK"))
        stamp = f.stem.replace("decisions-", "")
        items.append(
            f"<li><b>{stamp[:2]}:{stamp[2:]}</b> "
            f"<span class='hit'>{enters} ENTER</span> · "
            f"<span class='watch'>{watches} WATCH</span> · "
            f"<span class='skip'>{skips} SKIP</span></li>"
        )
    return "<ul class='history'>" + "".join(items) + "</ul>"


LOG_LEVEL_RE = re.compile(r"^\[(?P<ts>[^\]]+)\]\s+(?P<level>\S+)\s+(?P<msg>.*)$")


def render_pipeline_log(path: Path, max_lines: int = 30) -> str:
    text = safe_read(path)
    if not text:
        return "<p class='muted'>No pipeline log yet.</p>"
    today_prefix = f"[{date.today().isoformat()}"
    lines = [l for l in text.splitlines() if l.startswith(today_prefix)]
    if not lines:
        # fall back to whatever's there
        lines = text.splitlines()[-max_lines:]
    else:
        lines = lines[-max_lines:]
    out = []
    for line in reversed(lines):  # newest first
        m = LOG_LEVEL_RE.match(line)
        if m:
            level = m.group("level")
            cls = {
                "OK": "ok", "DONE": "ok", "SAVE": "ok",
                "RUN": "info", "START": "info", "DIFF": "info",
                "WAIT": "muted-row", "SKIP": "muted-row",
                "WARN": "warn", "FAIL": "bad", "ERROR": "bad", "ABORT": "bad",
            }.get(level, "info")
            out.append(
                f"<div class='log-row {cls}'>"
                f"<span class='log-ts'>{html.escape(m.group('ts')[11:])}</span>"
                f"<span class='log-lvl'>{html.escape(level)}</span>"
                f"<span class='log-msg'>{html.escape(m.group('msg'))}</span>"
                f"</div>"
            )
        else:
            out.append(f"<div class='log-row info'><span class='log-msg'>{html.escape(line)}</span></div>")
    return "<div class='logbox'>" + "".join(out) + "</div>"


def render_pipeline_health(today_dir: Path) -> str:
    """Quick health summary above the log."""
    text = safe_read(PIPELINE_LOG)
    today_prefix = f"[{date.today().isoformat()}"
    today_lines = [l for l in text.splitlines() if l.startswith(today_prefix)]
    runs = sum(1 for l in today_lines if " RUN " in l)
    skips = sum(1 for l in today_lines if " SKIP " in l)
    fails = sum(1 for l in today_lines if (" FAIL " in l or " ERROR " in l or " ABORT " in l))
    last_run_ts = ""
    for l in reversed(today_lines):
        m = LOG_LEVEL_RE.match(l)
        if m and m.group("level") in ("DONE", "RUN", "SKIP"):
            last_run_ts = m.group("ts")[11:]
            break
    pdf_present = any(today_dir.glob("*Issue*.pdf"))
    decisions_present = (today_dir / "decisions.json").exists()
    decision_versions = len(list((today_dir / "decisions").glob("decisions-*.json"))) if (today_dir / "decisions").exists() else 0

    def kpi(b, s):
        return f"<div class='health-kpi'><b>{b}</b><span>{s}</span></div>"

    return (
        "<div class='health'>"
        + kpi("✓" if pdf_present else "·", "today's PDF")
        + kpi("✓" if decisions_present else "·", "decisions")
        + kpi(str(decision_versions), "versions today")
        + kpi(str(runs), "runs today")
        + kpi(str(skips), "skipped (no change)")
        + kpi(str(fails), "errors today")
        + kpi(last_run_ts or "—", "last activity")
        + "</div>"
    )


def render_pavlov_validation(today_dir: Path) -> str:
    v = load_json(today_dir / "pavlov-validation.json")
    if not v:
        return "<p class='muted'>No validation snapshot yet today.</p>"
    s = v.get("summary") or {}
    rows = []
    for city, cd in (v.get("by_city") or {}).items():
        if not cd.get("issues"):
            continue
        details = "; ".join(
            f"{i['field']}: Pavlov={i.get('pavlov', i.get('pavlov_price_c'))} truth={i.get('truth', i.get('kalshi_ask_c'))} (Δ{i.get('diff', i.get('diff_c'))})"
            for i in cd["issues"][:3]
        )
        cls = "bad" if cd["trust_score"] < 70 else "warn"
        rows.append(
            f"<tr class='{cls}'><td>{html.escape(city)}</td>"
            f"<td>{cd['trust_score']}/100</td>"
            f"<td>{html.escape(details)}</td></tr>"
        )
    kpis = (
        "<div class='health'>"
        f"<div class='health-kpi'><b>{s.get('cities_checked',0)}</b><span>checked</span></div>"
        f"<div class='health-kpi'><b>{s.get('cities_with_issues',0)}</b><span>with issues</span></div>"
        f"<div class='health-kpi'><b>{s.get('high_severity_count',0)}</b><span>high severity</span></div>"
        "</div>"
    )
    if not rows:
        return kpis + "<p class='muted'>All cities agree with ground truth.</p>"
    return kpis + (
        "<table class='xc'><thead><tr><th>City</th><th>Trust</th>"
        "<th>Disagreements</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table>"
    )


def render_paper_book(today_dir: Path) -> str:
    book = load_json(today_dir / "paper-book.json")
    if not book:
        return "<p class='muted'>No paper positions opened yet today.</p>"
    open_rows = []
    for p in book.get("open_positions", []):
        box = f"{p.get('box_floor_f','?'):.0f}-{p.get('box_ceiling_f','?'):.0f}°F" if p.get('box_floor_f') is not None else "—"
        open_rows.append(
            f"<tr><td>{html.escape(p['city'])}</td>"
            f"<td>{box}</td>"
            f"<td>${p.get('size_dollars',0):.2f}</td>"
            f"<td>{p.get('fill_price_cents','?')}¢</td>"
            f"<td>{p.get('fill_temp_f','?')}°F</td>"
            f"<td>{html.escape((p.get('fill_time') or '')[11:19])}</td>"
            f"<td class='muted'>{html.escape(p.get('exit_trigger') or '—')}</td></tr>"
        )
    closed_rows = []
    for p in book.get("closed_positions", []):
        pl = p.get("estimated_pl_dollars", 0)
        pl_class = "hit" if pl >= 0 else "skip"
        closed_rows.append(
            f"<tr><td>{html.escape(p['city'])}</td>"
            f"<td>{html.escape((p.get('fill_time') or '')[11:19])} → "
            f"{html.escape((p.get('exit_time') or '')[11:19])}</td>"
            f"<td class='{pl_class}'>${pl:+.2f}</td>"
            f"<td>{html.escape(p.get('exit_reason') or '')}</td></tr>"
        )
    kill = book.get("kill_switch_remaining_dollars", 20)
    realized = book.get("realized_pl_dollars", 0)
    return (
        "<div class='health'>"
        f"<div class='health-kpi'><b>{len(book.get('open_positions',[]))}</b><span>open</span></div>"
        f"<div class='health-kpi'><b>{len(book.get('closed_positions',[]))}</b><span>closed</span></div>"
        f"<div class='health-kpi'><b>${realized:+.2f}</b><span>realized P/L</span></div>"
        f"<div class='health-kpi'><b>${kill:.2f}</b><span>kill-switch room</span></div>"
        "</div>"
        + (
            "<h3 style='font-size:11px;color:#94a3b8;margin:14px 0 6px;letter-spacing:0.06em;'>OPEN</h3>"
            "<table class='xc'><thead><tr><th>City</th><th>Box</th><th>Size</th>"
            "<th>Fill</th><th>Trigger temp</th><th>Time</th><th>Exit trigger</th></tr></thead>"
            f"<tbody>{''.join(open_rows)}</tbody></table>" if open_rows else ""
        )
        + (
            "<h3 style='font-size:11px;color:#94a3b8;margin:14px 0 6px;letter-spacing:0.06em;'>CLOSED</h3>"
            "<table class='xc'><thead><tr><th>City</th><th>Window</th><th>P/L</th>"
            "<th>Reason</th></tr></thead>"
            f"<tbody>{''.join(closed_rows)}</tbody></table>" if closed_rows else ""
        )
    )


def render_slack(today_dir: Path) -> str:
    text = safe_read(today_dir / "slack-messages.txt")
    if not text:
        return "<p class='muted'>No Slack messages captured today.</p>"
    blocks = text.strip().split("\n\n")
    # Show most recent first
    blocks = blocks[-8:][::-1]
    return "<div class='slack'>" + "".join(
        f"<div class='slack-msg'>{html.escape(b)}</div>" for b in blocks
    ) + "</div>"


def render_summary_card(d: dict) -> str:
    if not d:
        return "<div class='card big'><b>No decisions yet today.</b></div>"
    positions = d.get("positions", [])
    def act(p):
        return p.get("action") or p.get("decision")
    enters = [p for p in positions if act(p) == "ENTER"]
    watches = [p for p in positions if act(p) == "WATCH"]
    deployed = sum((p.get("size_dollars") or 0) for p in enters)
    meta = d.get("_meta", {})
    summary = d.get("daily_summary") or ""
    return f"""
    <div class="card big">
      <div class="hdr">
        <span>Issue #{d.get('issue_number','—')}</span>
        <span>{d.get('date','')}</span>
        <span class="muted">gen {meta.get('generated_at','')}</span>
      </div>
      <div class="kpis">
        <div><b>{len(enters)}</b><span>ENTER</span></div>
        <div><b>{len(watches)}</b><span>WATCH</span></div>
        <div><b>{sum(1 for p in positions if act(p) in ('SKIP','HARD_BLOCK'))}</b><span>SKIP</span></div>
        <div><b>${deployed:.2f}</b><span>deployed</span></div>
      </div>
      <p>{html.escape(summary)}</p>
    </div>
    """


CSS = """
:root { color-scheme: dark; }
* { box-sizing: border-box; }
body { font-family: ui-sans-serif, system-ui, -apple-system, "SF Pro", sans-serif;
       background:#0b0f1a; color:#e8edf5; margin:0; padding:24px; }
h1 { margin:0 0 4px; font-weight:600; }
h2 { margin:24px 0 12px; font-weight:500; color:#94a3b8; text-transform:uppercase; letter-spacing:0.08em; font-size:11px; }
.muted { color:#64748b; }
.bar { display:flex; gap:24px; align-items:baseline; margin-bottom:24px; }
.bar .right { margin-left:auto; color:#64748b; font-size:12px; }
.grid { display:grid; grid-template-columns: repeat(auto-fill, minmax(360px, 1fr)); gap:14px; }
.card { background:#111827; border-radius:10px; padding:14px 16px;
        box-shadow: 0 1px 0 rgba(255,255,255,0.05) inset, 0 6px 24px rgba(0,0,0,0.25); }
.card.big { padding:20px; margin-bottom:20px; }
.card.big .hdr { display:flex; gap:18px; font-weight:600; margin-bottom:14px; }
.card.big .kpis { display:flex; gap:32px; margin:6px 0 12px; }
.card.big .kpis div { display:flex; flex-direction:column; }
.card.big .kpis b { font-size:24px; }
.card.big .kpis span { color:#64748b; font-size:11px; text-transform:uppercase; letter-spacing:0.06em; }
.row.top { display:flex; align-items:center; gap:10px; margin-bottom:8px; }
.row.meta { display:flex; gap:14px; color:#94a3b8; font-size:12px; flex-wrap:wrap; margin-bottom:8px; }
.city { font-weight:600; font-size:16px; }
.badge { padding:3px 10px; border-radius:999px; font-size:11px; color:#0b0f1a; font-weight:700; }
.trigger { font-family: ui-monospace, Menlo, monospace; font-size:11px; color:#cbd5e1; }
.reason { color:#cbd5e1; font-size:13px; margin-top:8px; line-height:1.5; }
.flags { margin-top:8px; }
.flag { display:inline-block; background:#1f2937; color:#fbbf24;
        font-size:10px; padding:2px 6px; border-radius:4px; margin-right:4px; margin-top:4px; }
.score { margin-left:auto; font-family:ui-monospace,Menlo,monospace; color:#cbd5e1;
         font-size:11px; background:#0f1828; padding:2px 8px; border-radius:6px; }
.hard-block { background:#3a0d0d; color:#fca5a5; padding:6px 10px;
              border-radius:6px; font-size:11px; margin:6px 0; }
table.xc { width:100%; border-collapse:collapse; font-size:12px; }
table.xc th, table.xc td { padding:6px 10px; text-align:left; }
table.xc thead { color:#64748b; font-weight:500; font-size:10px; text-transform:uppercase; }
table.xc tbody tr.ok    td { background:#0f1f1a; }
table.xc tbody tr.warn  td { background:#1f1a0d; }
table.xc tbody tr.bad   td { background:#1f0f0f; }
ul.history { list-style:none; padding:0; margin:0; }
ul.history li { padding:6px 0; border-bottom:1px solid #1f2937; font-size:12px; }
.history .hit { color:#34d399; } .history .watch { color:#fbbf24; } .history .skip { color:#f87171; }
.slack { display:flex; flex-direction:column; gap:8px; }
.slack-msg { background:#111827; padding:10px 12px; border-radius:8px;
             font-size:12px; white-space:pre-wrap; color:#cbd5e1; }
.health { display:flex; gap:18px; flex-wrap:wrap; margin-bottom:12px; }
.health-kpi { background:#111827; padding:8px 14px; border-radius:8px;
              display:flex; flex-direction:column; min-width:90px; }
.health-kpi b { font-size:18px; color:#e8edf5; }
.health-kpi span { color:#64748b; font-size:10px; text-transform:uppercase; letter-spacing:0.06em; }
.logbox { background:#111827; border-radius:10px; padding:8px 12px;
          font-family: ui-monospace, Menlo, monospace; font-size:11px;
          max-height:360px; overflow-y:auto; }
.log-row { display:flex; gap:10px; padding:3px 0; border-bottom:1px solid #1f2937; }
.log-row:last-child { border-bottom:none; }
.log-ts  { color:#64748b; min-width:60px; }
.log-lvl { font-weight:700; min-width:50px; }
.log-msg { color:#cbd5e1; flex:1; }
.log-row.ok  .log-lvl { color:#34d399; }
.log-row.info.log-lvl { color:#60a5fa; }
.log-row.warn       { background:#1f1a0d; }
.log-row.warn  .log-lvl { color:#fbbf24; }
.log-row.bad        { background:#1f0f0f; }
.log-row.bad   .log-lvl { color:#f87171; }
.log-row.muted-row .log-msg, .log-row.muted-row .log-lvl { color:#64748b; }
"""


def main() -> int:
    today = date.today()
    today_dir = REPORTS_ROOT / today.isoformat()
    decisions = load_json(today_dir / "decisions.json")
    forecast = load_json(today_dir / "forecast-check.json")
    decisions_dir = today_dir / "decisions"
    generated = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    positions_html = "".join(render_position_card(p) for p in (decisions.get("positions") or []))
    if not positions_html:
        positions_html = "<p class='muted'>No positions evaluated yet.</p>"

    html_out = f"""<!doctype html>
<html><head>
<meta charset="utf-8">
<meta http-equiv="refresh" content="60">
<title>Purple Salmon · {today.isoformat()}</title>
<style>{CSS}</style>
</head><body>
<div class="bar">
  <h1>Purple Salmon · {today.isoformat()}</h1>
  <div class="right">refreshed {generated} · auto-reload 60s</div>
</div>

{render_summary_card(decisions)}

<h2>Paper book (simulated trades)</h2>
{render_paper_book(today_dir)}

<h2>Pavlov validation (vs ground truth)</h2>
{render_pavlov_validation(today_dir)}

<h2>Pipeline health</h2>
{render_pipeline_health(today_dir)}
{render_pipeline_log(PIPELINE_LOG, 30)}

<h2>Positions</h2>
<div class="grid">{positions_html}</div>

<h2>Independent forecast cross-check</h2>
{render_cross_check(forecast, decisions)}

<h2>Today's decision history</h2>
{render_history(decisions_dir)}

<h2>Slack activity</h2>
{render_slack(today_dir)}

</body></html>
"""
    OUT_PATH.write_text(html_out, encoding="utf-8")
    print(f"[ok] {OUT_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
