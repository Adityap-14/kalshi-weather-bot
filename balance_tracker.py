"""Track balance history + detect deposits → 24h soak period.

Run every pipeline tick. Reads current Kalshi balance, appends to
balance-history.jsonl, and detects deposit events (positive jump > $5 not
explained by realized P&L). On deposit detection, writes a `.deposit-soak`
marker file that lasts 24h.

live_trader respects `.deposit-soak` by capping per-position size at the
PRE-deposit level (not new max).
"""
import json
from datetime import datetime, timedelta
from pathlib import Path

from kalshi_auth import KalshiClient

REPORTS_ROOT = Path(r"C:\Reports\PurpleSalmon")
BALANCE_HISTORY = REPORTS_ROOT / "balance-history.jsonl"
SOAK_MARKER = REPORTS_ROOT / ".deposit-soak"
DEPOSIT_DETECTION_THRESHOLD_DOLLARS = 5.0  # jump > $5 = likely deposit
SOAK_HOURS = 24


def load_balance_history() -> list[dict]:
    if not BALANCE_HISTORY.exists():
        return []
    rows = []
    for line in BALANCE_HISTORY.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except Exception:
            pass
    return rows


def detect_deposit(prev_total: float, current_total: float, realized_today: float) -> bool:
    """Heuristic: positive jump > $5 not explained by today's realized P&L."""
    delta = current_total - prev_total
    if delta < DEPOSIT_DETECTION_THRESHOLD_DOLLARS:
        return False
    # If today's realized P&L explains the jump, not a deposit
    if abs(delta - realized_today) < 1.0:
        return False
    return True


def write_soak_marker(reason: str) -> None:
    payload = {
        "started_at": datetime.now().isoformat(timespec="seconds"),
        "expires_at": (datetime.now() + timedelta(hours=SOAK_HOURS)).isoformat(timespec="seconds"),
        "reason": reason,
    }
    SOAK_MARKER.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def soak_active() -> tuple[bool, dict | None]:
    """Return (is_active, payload). Soak expires after SOAK_HOURS."""
    if not SOAK_MARKER.exists():
        return False, None
    try:
        p = json.loads(SOAK_MARKER.read_text(encoding="utf-8"))
        exp = datetime.fromisoformat(p["expires_at"])
        if datetime.now() > exp:
            SOAK_MARKER.unlink(missing_ok=True)
            return False, None
        return True, p
    except Exception:
        return False, None


def main() -> int:
    c = KalshiClient()
    b = c.get_balance() or {}
    cash = (b.get("balance") or 0) / 100
    portfolio = (b.get("portfolio_value") or 0) / 100
    total = cash + portfolio

    # Realized P&L for today
    today_iso = datetime.now().date().isoformat()
    realized_today = 0.0
    pos = c.get_positions() or {}
    for p in pos.get("market_positions") or []:
        ts = (p.get("last_updated_ts") or "")[:10]
        if ts == today_iso:
            try:
                realized_today += float(p.get("realized_pnl_dollars") or 0)
            except Exception:
                pass

    # Detect deposit
    hist = load_balance_history()
    prev_total = hist[-1].get("total") if hist else total
    is_deposit = detect_deposit(prev_total, total, realized_today)

    if is_deposit:
        reason = f"detected deposit: ${prev_total:.2f} → ${total:.2f} (realized today ${realized_today:.2f})"
        write_soak_marker(reason)
        print(f"[deposit-detected] {reason}")

    # Append to history
    row = {
        "ts": datetime.now().isoformat(timespec="seconds"),
        "cash": cash,
        "portfolio": portfolio,
        "total": total,
        "realized_today": realized_today,
        "deposit_detected": is_deposit,
    }
    with BALANCE_HISTORY.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")
    print(f"[ok] balance ${total:.2f}  cash ${cash:.2f}  portfolio ${portfolio:.2f}")
    if SOAK_MARKER.exists():
        soak, p = soak_active()
        if soak:
            print(f"[soak-active] expires {p['expires_at']}")
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
