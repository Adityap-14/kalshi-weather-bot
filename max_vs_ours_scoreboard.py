"""Local scoreboard comparing Maxwell legs to our paper/live choices."""

import json
import math
import re
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

REPORTS = Path(r"C:\Reports\PurpleSalmon")
OUT_JSON = REPORTS / "max-vs-ours-scoreboard.json"
OUT_MD = REPORTS / "max-vs-ours-scoreboard.md"


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8", errors="replace"))


def load_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            out.append(json.loads(line))
        except Exception:
            pass
    return out


def ticker_leg(ticker: str | None) -> tuple[int | None, int | None]:
    m = re.search(r"-B(\d+(?:\.5)?)$", ticker or "")
    if not m:
        return None, None
    lo = math.floor(float(m.group(1)))
    return lo, lo + 1


def fmt_leg(leg: tuple[float | None, float | None] | None) -> str:
    if not leg or leg[0] is None or leg[1] is None:
        return "-"
    return f"{int(leg[0])}-{int(leg[1])}"


def in_range(leg, rng) -> bool:
    if not leg or not rng or leg[0] is None or rng[0] is None:
        return False
    return float(leg[0]) >= float(rng[0]) and float(leg[1]) <= float(rng[1])


def classify(leg, pos: dict | None) -> str:
    if not pos:
        return "no_maxwell_row"
    primary = (pos.get("momentum_primary_leg_floor_f"),
               pos.get("momentum_primary_leg_ceiling_f"))
    alt = (pos.get("momentum_alt_leg_floor_f"),
           pos.get("momentum_alt_leg_ceiling_f"))
    box = (pos.get("box_floor_f"), pos.get("box_ceiling_f"))
    if in_range(leg, primary):
        return "primary"
    if in_range(leg, alt):
        return "alt"
    if in_range(leg, box):
        return "inside_box"
    return "outside_box"


def snapshot_minute(path: Path) -> int | None:
    m = re.search(r"decisions-(\d{2})(\d{2})\.json$", path.name)
    if not m:
        return None
    return int(m.group(1)) * 60 + int(m.group(2))


def ts_minute(ts: str | None) -> int | None:
    try:
        d = datetime.fromisoformat(ts or "")
        return d.hour * 60 + d.minute
    except Exception:
        return None


def decision_snapshots(day: str) -> list[tuple[int, Path, dict[str, dict]]]:
    folder = REPORTS / day
    out = []
    ddir = folder / "decisions"
    if ddir.exists():
        for p in sorted(ddir.glob("decisions-*.json")):
            minute = snapshot_minute(p)
            if minute is None:
                continue
            try:
                j = load_json(p)
            except Exception:
                continue
            out.append((minute, p, {r.get("city"): r for r in j.get("positions") or [] if r.get("city")}))
    if not out and (folder / "decisions.json").exists():
        try:
            j = load_json(folder / "decisions.json")
            out.append((1439, folder / "decisions.json",
                        {r.get("city"): r for r in j.get("positions") or [] if r.get("city")}))
        except Exception:
            pass
    return out


def decision_at(day: str, ts: str | None, city: str | None) -> tuple[Path | None, dict | None]:
    snaps = decision_snapshots(day)
    if not snaps or not city:
        return None, None
    minute = ts_minute(ts)
    chosen = None
    if minute is not None:
        prior = [s for s in snaps if s[0] <= minute]
        chosen = prior[-1] if prior else snaps[0]
    else:
        chosen = snaps[-1]
    return chosen[1], chosen[2].get(city)


def all_pdf_positions() -> list[dict]:
    out = []
    for p in sorted(REPORTS.glob("20*/pdf-extraction-cache.json")):
        try:
            j = load_json(p)
        except Exception:
            continue
        ext = j.get("extraction") or {}
        day = ext.get("date") or p.parent.name
        for pos in ext.get("analyzed_positions") or []:
            out.append({"date": day, "file": str(p), **pos})
    return out


def live_rows(trade_pl: dict[tuple[str, str], dict]) -> list[dict]:
    rows = []
    for p in sorted(REPORTS.glob("20*/live-trades.jsonl")):
        day = p.parent.name
        for ev in load_jsonl(p):
            if ev.get("type") not in ("ORDER_PLACED", "ARB_PLACED"):
                continue
            city = ev.get("city")
            ticker = ev.get("ticker")
            snap_path, pos = decision_at(day, ev.get("ts"), city)
            leg = ticker_leg(ticker)
            ledger = trade_pl.get((day, ticker), {})
            rows.append({
                "date": day,
                "ts": ev.get("ts"),
                "city": city,
                "ticker": ticker,
                "leg": fmt_leg(leg),
                "classification": classify(leg, pos),
                "snapshot": str(snap_path) if snap_path else None,
                "maxwell_box": fmt_leg((pos or {}).get("box_floor_f") and (
                    (pos or {}).get("box_floor_f"), (pos or {}).get("box_ceiling_f"))),
                "maxwell_primary": fmt_leg(((pos or {}).get("momentum_primary_leg_floor_f"),
                                            (pos or {}).get("momentum_primary_leg_ceiling_f"))),
                "maxwell_alt": fmt_leg(((pos or {}).get("momentum_alt_leg_floor_f"),
                                        (pos or {}).get("momentum_alt_leg_ceiling_f"))),
                "matrix_action": (pos or {}).get("action"),
                "pdf_status": (pos or {}).get("pdf_status"),
                "net_pl_dollars": ledger.get("net_pl_dollars"),
                "fees_dollars": ledger.get("fees_dollars"),
                "status": ledger.get("status"),
            })
    return rows


def paper_rows() -> list[dict]:
    rows = []
    for p in sorted(REPORTS.glob("20*/paper-book.json")):
        day = p.parent.name
        try:
            j = load_json(p)
        except Exception:
            continue
        for group in ("open_positions", "closed_positions"):
            for posn in j.get(group) or []:
                city = posn.get("city")
                ticker = posn.get("kalshi_ticker")
                _, dec = decision_at(day, posn.get("opened_at_run"), city)
                leg = ticker_leg(ticker)
                rows.append({
                    "date": day,
                    "city": city,
                    "ticker": ticker,
                    "leg": fmt_leg(leg),
                    "classification": classify(leg, dec),
                    "status": posn.get("status"),
                    "estimated_pl_dollars": posn.get("estimated_pl_dollars"),
                    "selection_method": posn.get("leg_selection_method"),
                })
    return rows


def main() -> int:
    ledger_rows = load_jsonl(REPORTS / "trade-ledger.jsonl")
    trade_pl = {(r.get("date"), r.get("ticker")): r for r in ledger_rows}
    pdf_rows = all_pdf_positions()
    live = live_rows(trade_pl)
    paper = paper_rows()

    live_counts = Counter(r["classification"] for r in live)
    paper_counts = Counter(r["classification"] for r in paper)
    live_pl = defaultdict(float)
    live_pl_n = Counter()
    for r in live:
        if r.get("net_pl_dollars") is not None:
            live_pl[r["classification"]] += float(r["net_pl_dollars"])
            live_pl_n[r["classification"]] += 1

    payload = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "pdf_positions": len(pdf_rows),
        "pdf_approved": sum(1 for r in pdf_rows if str(r.get("pdf_status")).upper() == "APPROVED"),
        "live_counts": dict(live_counts),
        "paper_counts": dict(paper_counts),
        "live_pl_by_class": {
            k: {"n": live_pl_n[k], "net_pl_dollars": round(v, 4)}
            for k, v in sorted(live_pl.items())
        },
        "live": live,
        "paper": paper,
    }
    OUT_JSON.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    lines = ["# Max Vs Ours Scoreboard", ""]
    lines.append(f"Generated: {payload['generated_at']}")
    lines.append("")
    lines.append(f"- PDF extracted positions: {payload['pdf_positions']}")
    lines.append(f"- PDF APPROVED positions: {payload['pdf_approved']}")
    lines.append(f"- Live orders: {len(live)}")
    lines.append(f"- Paper positions: {len(paper)}")
    lines.append("")
    lines.append("## Live Classification")
    lines.append("| Class | Orders | Known P&L |")
    lines.append("|-------|--------|-----------|")
    for cls in sorted(live_counts):
        pl = live_pl.get(cls, 0.0)
        n = live_pl_n.get(cls, 0)
        lines.append(f"| {cls} | {live_counts[cls]} | ${pl:+.2f} ({n} known) |")
    lines.append("")
    lines.append("## Live Orders")
    lines.append("| Date | City | Ours | Class | Max Primary | Max Alt | Max Box | Action | Net |")
    lines.append("|------|------|------|-------|-------------|---------|---------|--------|-----|")
    for r in live:
        net = "-" if r.get("net_pl_dollars") is None else f"${float(r['net_pl_dollars']):+.2f}"
        lines.append(
            f"| {r['date']} | {r.get('city')} | {r.get('leg')} | {r['classification']} | "
            f"{r.get('maxwell_primary')} | {r.get('maxwell_alt')} | {r.get('maxwell_box')} | "
            f"{r.get('matrix_action')} | {net} |"
        )
    lines.append("")
    lines.append("## Paper Classification")
    lines.append("| Class | Positions |")
    lines.append("|-------|-----------|")
    for cls in sorted(paper_counts):
        lines.append(f"| {cls} | {paper_counts[cls]} |")
    OUT_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")

    print(f"[ok] wrote {OUT_JSON}")
    print(f"[ok] wrote {OUT_MD}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
