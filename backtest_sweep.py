"""Run replay.py across multiple days with different parameter sweeps.
Outputs grid of net P&L per (param_set, date).
"""
import json
import subprocess
import sys
from datetime import date as _date
from pathlib import Path

REPORTS = Path(r"C:\Reports\PurpleSalmon")


def run_replay(d: str, **overrides) -> dict:
    args = [sys.executable, "replay.py", d, "--no-kill"]
    for k, v in overrides.items():
        if k == "no_pre_trigger" and v:
            args.append("--no-pre-trigger")
        else:
            args.extend([f"--{k.replace('_', '-')}", str(v)])
    try:
        proc = subprocess.run(args, capture_output=True, text=True, timeout=120)
    except Exception as e:
        return {"error": str(e)}
    # Read the json output
    json_path = REPORTS / d / "backtest.json"
    if not json_path.exists():
        return {"error": "no json output"}
    try:
        return json.loads(json_path.read_text(encoding="utf-8"))
    except Exception as e:
        return {"error": str(e)}


def main() -> None:
    dates = ["2026-05-17", "2026-05-18", "2026-05-19", "2026-05-20",
             "2026-05-21", "2026-05-22", "2026-05-23", "2026-05-24"]

    sweeps = [
        ("baseline (50% stop)", {"hard_stop_pct": 0.50}),
        ("tighter stop (60%)", {"hard_stop_pct": 0.60}),
        ("looser stop (40%)", {"hard_stop_pct": 0.40}),
        ("very loose stop (30%)", {"hard_stop_pct": 0.30}),
        ("no pre-trigger", {"hard_stop_pct": 0.50, "no_pre_trigger": True}),
        ("anchor EV 20", {"hard_stop_pct": 0.50, "anchor_ev": 20}),
        ("anchor EV 40", {"hard_stop_pct": 0.50, "anchor_ev": 40}),
    ]

    grid: dict[str, dict[str, float]] = {}
    for sweep_name, params in sweeps:
        grid[sweep_name] = {}
        for d in dates:
            res = run_replay(d, **params)
            pnl = res.get("net_pl") if "error" not in res else None
            grid[sweep_name][d] = pnl

    # Print grid
    print(f"{'Sweep':<24} | " + " | ".join(f"{d[-5:]:>6}" for d in dates) + f" | {'TOTAL':>7}")
    print("-" * 100)
    for sweep_name, days in grid.items():
        row = []
        total = 0.0
        for d in dates:
            v = days.get(d)
            if v is None:
                row.append("  N/A ")
            else:
                row.append(f"{v:+6.2f}")
                total += v
        print(f"{sweep_name:<24} | " + " | ".join(row) + f" | {total:+7.2f}")


if __name__ == "__main__":
    main()
