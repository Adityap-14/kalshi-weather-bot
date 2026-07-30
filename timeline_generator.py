"""Generate human-readable timeline.md for today.

Reads live-trades.jsonl + pipeline.log + decisions snapshots and writes a
plain-English narrative of everything that happened today. Auto-regenerates
on each pipeline tick.

Output: C:\\Reports\\PurpleSalmon\\<today>\\timeline.md
"""
import json
from datetime import date
from pathlib import Path

REPORTS = Path(r"C:\Reports\PurpleSalmon")
PIPELINE_LOG = Path(r"C:\Reports\pipeline.log")


def load_jsonl(p: Path) -> list[dict]:
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except Exception:
            pass
    return out


def format_event(e: dict) -> str | None:
    """Render one live-trades event as a human-readable line, or None to skip."""
    ts = e.get("ts", "")[11:16]
    t = e.get("type", "")
    city = e.get("city", "")
    tkr_short = (e.get("ticker") or "")
    if "-B" in tkr_short:
        tkr_short = "B" + tkr_short.rsplit("-B", 1)[1]

    if t == "RUN_START":
        bal = e.get("balance_dollars")
        rp = e.get("realized_pl_today_dollars")
        if bal is not None:
            return f"**{ts}** — Pipeline tick. Balance ${bal:.2f}, realized P&L today ${rp:.2f}"
        return None

    if t == "RUN_END":
        return None  # noise

    if t == "ANCHOR_PLAY":
        ev = e.get("ev_cents")
        v7 = e.get("v7")
        ask = e.get("market_ask")
        return (f"  ↳ Anchor override: {city} {tkr_short} V7={v7} ask={ask}¢ → "
                f"EV {ev}¢ (≥30¢ triggers anchor)")

    if t == "PRE_TRIGGER_ENTRY":
        reason = (e.get("reason") or "")[:90]
        return f"  ↳ Pre-trigger: {city} ({reason})"

    if t == "ORDER_ATTEMPT":
        o = e.get("order") or {}
        return (f"  ↳ Order attempt: {city} {tkr_short} BUY {o.get('count')}c "
                f"@ {o.get('yes_price')}¢")

    if t == "ORDER_PLACED":
        resp = (e.get("response") or {}).get("order") or {}
        price = resp.get("yes_price_dollars")
        cnt = resp.get("fill_count_fp")
        return f"**{ts}** ✓ BUY {city} {tkr_short} — {cnt}c @ ${price}"

    if t == "ORDER_FAILED":
        return f"**{ts}** ✗ BUY FAILED {city} {tkr_short} — {e.get('error','')[:80]}"

    if t == "EXIT_PRICING":
        return None  # noise

    if t == "EXIT_ATTEMPT":
        reason = (e.get("reason") or "")[:100]
        o = e.get("order") or {}
        return (f"**{ts}** → EXIT ATTEMPT {city} {tkr_short} — sell {o.get('count')}c "
                f"@ {o.get('yes_price')}¢. Reason: {reason}")

    if t == "EXIT_PLACED":
        reason = (e.get("reason") or "")[:100]
        return f"**{ts}** ✓ EXIT PLACED {city} {tkr_short} — {reason}"

    if t == "EXIT_FAILED":
        return f"**{ts}** ✗ EXIT FAILED {city} {tkr_short} — {e.get('reason','')[:80]}"

    if t == "SKIP_ORDER":
        reason = (e.get("reason") or "")[:90]
        if "already traded today" in reason:
            return None  # noise
        return f"  ↳ Skip {city} {tkr_short}: {reason}"

    if t == "WAIT":
        return None  # noise — pre-trigger entry covers this

    if t == "CANCEL_STALE":
        return f"  ↳ Cancel stale {e.get('action','?')} {tkr_short}: {(e.get('reason') or '')[:80]}"

    if t == "KILL_ACTIVE":
        return f"**{ts}** ⛔ KILL ACTIVE — {e.get('reason','')[:80]}"

    if t == "FILL_OUTCOME":
        # Already captured by ORDER_PLACED — skip
        return None

    if t == "ARB_PLACED":
        return f"**{ts}** ✓ ARB BUY {city} {tkr_short}"

    if t == "DRY_RUN_ORDER" or t == "DRY_RUN_EXIT":
        return f"  ↳ (dry-run) {t} {city} {tkr_short}"

    return None  # unknown event type, skip


def summarize_decisions(folder: Path) -> str:
    """Read latest decisions.json + show what matrix decided."""
    dpath = folder / "decisions.json"
    if not dpath.exists():
        return ""
    try:
        d = json.loads(dpath.read_text(encoding="utf-8"))
    except Exception:
        return ""
    picks = d.get("positions") or []
    if not picks:
        return ""
    lines = ["", "## Current matrix decisions", ""]
    for p in picks:
        action = p.get("action", "?")
        emoji = {"ENTER": "✓", "WATCH": "👁", "SKIP": "—", "HARD_BLOCK": "⛔"}.get(action, "?")
        lines.append(
            f"- {emoji} **{p.get('city')}** {p.get('box_floor_f')}-{p.get('box_ceiling_f')} · "
            f"{action} · score {p.get('score')}/{p.get('threshold')} · ${p.get('size_dollars')}"
        )
        # Maxwell's exit playbook (5/21 — extracted from PDF, not yet auto-executed)
        playbook = p.get("exit_playbook") or []
        if playbook:
            lines.append(f"  - _Maxwell exit playbook:_")
            for row in playbook:
                t = row.get("time", "?")
                c = row.get("condition", "?")
                a = row.get("action", "?")
                lines.append(f"    - **{t}** · {c} → {a}")
    return "\n".join(lines) + "\n"


def summarize_positions() -> str:
    """Snapshot current Kalshi positions + balance."""
    try:
        from kalshi_auth import KalshiClient
    except Exception:
        return ""
    try:
        c = KalshiClient()
        b = c.get_balance() or {}
        pos = (c.get_positions() or {}).get("market_positions") or []
        cash = b.get("balance", 0) / 100
        port = b.get("portfolio_value", 0) / 100
        open_pos = [p for p in pos if float(p.get("position_fp") or 0) != 0]
    except Exception:
        return ""
    lines = ["", "## Current account state", "",
             f"- Cash: ${cash:.2f}",
             f"- Portfolio value (open positions): ${port:.2f}",
             f"- Total: ${cash + port:.2f}"]
    if open_pos:
        lines.append("- Open positions:")
        for p in open_pos:
            t = p.get("ticker", "")
            tkr_short = "B" + t.rsplit("-B", 1)[1] if "-B" in t else t
            fp = p.get("position_fp")
            exp = p.get("market_exposure_dollars")
            city = t.split("-")[0]
            lines.append(f"  - {city} {tkr_short} · {fp} contracts · ${exp} exposure")
    else:
        lines.append("- No open positions")
    return "\n".join(lines) + "\n"


def render_timeline(today: date) -> str:
    folder = REPORTS / today.isoformat()
    if not folder.exists():
        return ""
    trades = load_jsonl(folder / "live-trades.jsonl")

    lines = [
        f"# Trading Timeline — {today.isoformat()}",
        "",
        f"_Last updated: {__import__('datetime').datetime.now().strftime('%H:%M:%S')}_",
        "",
        "## Events",
        "",
    ]
    for e in trades:
        rendered = format_event(e)
        if rendered:
            lines.append(rendered)

    # Append decision matrix summary
    lines.append(summarize_decisions(folder))
    # Append current account state
    lines.append(summarize_positions())

    return "\n".join(lines)


def main() -> int:
    today = date.today()
    folder = REPORTS / today.isoformat()
    folder.mkdir(parents=True, exist_ok=True)
    out = render_timeline(today)
    if not out:
        return 0
    out_path = folder / "timeline.md"
    out_path.write_text(out, encoding="utf-8")
    print(f"wrote {out_path}")
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
