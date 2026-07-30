"""
prune_old_data.py

Nightly housekeeping: trim per-tick history files so they don't grow forever,
and bundle ancient day folders. Runs once a day via Task Scheduler.

Kept by default:
  - All day folders (PDF + summaries + decisions) — small text, useful for audit
  - kalshi-history.jsonl: last 7 days only (keep recent for tape inspection)
  - forecast-history.jsonl: last 7 days
  - tape-*.jsonl per-position price tapes: kept (small, per-position files)
"""

import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

REPORTS_ROOT = Path(r"C:\Reports\PurpleSalmon")
HISTORY_RETENTION_DAYS = 7


def prune_jsonl_by_age(path: Path, cutoff_iso: str) -> tuple[int, int]:
    if not path.exists():
        return 0, 0
    lines_before = 0
    lines_kept_records: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        lines_before += 1
        try:
            rec = json.loads(line)
            ts = rec.get("ts") or rec.get("captured_at") or ""
            if ts >= cutoff_iso:
                lines_kept_records.append(line)
        except Exception:
            # Keep unparseable lines so we don't silently lose data
            lines_kept_records.append(line)
    path.write_text("\n".join(lines_kept_records) + "\n", encoding="utf-8")
    return lines_before, len(lines_kept_records)


def main() -> int:
    cutoff = (datetime.now() - timedelta(days=HISTORY_RETENTION_DAYS)).isoformat(timespec="seconds")
    print(f"[prune] keeping records since {cutoff}")

    total_dropped = 0
    for folder in REPORTS_ROOT.iterdir():
        if not folder.is_dir():
            continue
        for fname in ("kalshi-history.jsonl", "forecast-history.jsonl"):
            p = folder / fname
            before, after = prune_jsonl_by_age(p, cutoff)
            dropped = before - after
            if dropped > 0:
                print(f"[prune] {p.name} in {folder.name}: {before} → {after} ({dropped} dropped)")
                total_dropped += dropped

    print(f"[done] dropped {total_dropped} stale history rows")
    return 0


if __name__ == "__main__":
    sys.exit(main())
