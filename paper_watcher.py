"""
paper_watcher.py

Paper-trades the matrix's ENTER recommendations. Runs on every pipeline tick.

For each ENTER in today's decisions.json:
  - Parse the PDF entry trigger (e.g. "KIAH >= 84F at 10AM CDT")
  - Check the station's peak_so_far from forecast-check.json
  - If threshold met and we don't already have a position → open paper position
    at the PDF's expected box cost

For each open paper position:
  - Re-evaluate the matrix decision for that city
  - If decision flipped to SKIP/HARD_BLOCK → close (auto-stop)
  - If peak_so_far breaches box floor or ceiling by ≥2°F → close
  - Otherwise hold

State lives in C:\\Reports\\PurpleSalmon\\<date>\\paper-book.json so it survives
between pipeline ticks. No real money is ever moved.
"""

import json
import re
import sys
from datetime import date, datetime
from pathlib import Path

from leg_selector import box_favorite, select_kalshi_market

REPORTS_ROOT = Path(r"C:\Reports\PurpleSalmon")
ACCOUNT_CAPITAL = 100.0
DAILY_MAX_LOSS = 20.0


def today_dir() -> Path:
    return REPORTS_ROOT / date.today().isoformat()


def load_json(path: Path) -> dict | None:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def load_book() -> dict:
    book = load_json(today_dir() / "paper-book.json")
    if not book:
        book = {
            "open_positions": [],
            "closed_positions": [],
            "realized_pl_dollars": 0.0,
            "kill_switch_remaining_dollars": DAILY_MAX_LOSS,
        }
    return book


def save_book(book: dict) -> None:
    today_dir().mkdir(parents=True, exist_ok=True)
    (today_dir() / "paper-book.json").write_text(
        json.dumps(book, indent=2), encoding="utf-8"
    )


def parse_entry_trigger(text: str) -> dict | None:
    """Pull station, threshold °F, and trigger time from a PDF entry trigger string."""
    if not text:
        return None
    sta = re.search(r"\b([A-Z]{4})\b", text)
    thr = re.search(r">=\s*(\d+)\s*(?:°|F)|≥\s*(\d+)\s*(?:°|F)", text)
    if not sta or not thr:
        return None
    threshold = int(thr.group(1) or thr.group(2))
    return {"station": sta.group(1), "threshold_f": threshold, "raw": text}


def station_obs_for(forecast: dict, station_code: str) -> dict | None:
    for city, data in (forecast.get("cities") or {}).items():
        if data.get("station") == station_code:
            return {"city": city, **data}
    return None


def pavlov_card_for(pavlov: dict | None, city: str) -> dict | None:
    if not pavlov:
        return None
    for c in pavlov.get("position_cards") or []:
        if (c.get("city") or "").lower() == (city or "").lower():
            return c
    return None


def kalshi_market_for(kalshi: dict | None, city: str, box_floor: float | None,
                      box_ceiling: float | None) -> dict | None:
    """Pick the in-box Kalshi market currently favored by price."""
    return box_favorite(kalshi, city, box_floor, box_ceiling)
    """Pick the best Kalshi B-market overlapping the PDF box.

    Maxwell's PDF "box 89-92" is 4°F wide. Kalshi has 2°F B-markets (B89.5 = 89-90,
    B91.5 = 91-92). Both are *inside* the PDF box. We pick the one with the highest
    yes_ask (the market's preferred outcome) — that's the most liquid leg with
    real consensus. If no market is fully inside, fall back to closest by floor.
    """
    if not kalshi or box_floor is None or box_ceiling is None:
        return None
    city_data = (kalshi.get("by_city") or {}).get(city)
    if not city_data:
        return None

    inside: list[dict] = []
    overlap: list[dict] = []
    for m in city_data.get("markets") or []:
        if m.get("strike_type") != "between":
            continue
        floor = m.get("floor_strike")
        cap = m.get("cap_strike")
        if floor is None or cap is None:
            continue
        # Inside Maxwell's box: B-floor >= box_floor and B-cap <= box_ceiling
        if float(floor) >= float(box_floor) and float(cap) <= float(box_ceiling):
            inside.append(m)
        # Or at least overlaps
        elif float(cap) >= float(box_floor) and float(floor) <= float(box_ceiling):
            overlap.append(m)

    candidates = inside or overlap
    if not candidates:
        return None
    # Prefer the market with the highest yes_ask (market's most-favored outcome)
    candidates.sort(key=lambda m: m.get("yes_ask_cents") or 0, reverse=True)
    return candidates[0]


def append_price_tape(city: str, box_cost: int | None, mkt: float | None,
                      actual_high: float | None) -> None:
    tape = today_dir() / f"tape-{city.replace(' ', '_')}.jsonl"
    rec = {
        "ts": datetime.now().isoformat(timespec="seconds"),
        "box_cost_cents": box_cost,
        "mkt_implied_f": mkt,
        "actual_high_f": actual_high,
    }
    tape.parent.mkdir(parents=True, exist_ok=True)
    with tape.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\n")


def is_entry_triggered(forecast: dict, station_code: str, threshold_f: float) -> tuple[bool, float | None, str | None]:
    """Return (triggered, temp_at_trigger, timestamp)."""
    obs_data = station_obs_for(forecast, station_code)
    if not obs_data:
        return False, None, None
    obs = obs_data.get("station_obs") or {}
    peak = obs.get("peak_so_far_f")
    peak_time = obs.get("peak_so_far_time")
    current = obs.get("temp_f")
    if peak is not None and peak >= threshold_f:
        return True, peak, peak_time
    if current is not None and current >= threshold_f:
        return True, current, obs.get("observed_at")
    return False, peak if peak is not None else current, None


def check_exit_for_open_position(
    pos: dict, forecast: dict, matrix_action: str | None
) -> tuple[bool, str | None]:
    """Return (should_exit, reason)."""
    # 1. Matrix flipped to SKIP / HARD_BLOCK → auto-stop
    if matrix_action in ("SKIP", "HARD_BLOCK"):
        return True, f"matrix flipped to {matrix_action}"

    # 2. peak breached box bounds by ≥2°F
    obs_data = station_obs_for(forecast, pos.get("station") or "")
    if obs_data:
        peak = (obs_data.get("station_obs") or {}).get("peak_so_far_f")
        if peak is not None:
            floor = pos.get("box_floor_f")
            ceil = pos.get("box_ceiling_f")
            if ceil is not None and peak >= ceil + 2:
                return True, f"peak {peak}F broke ceiling {ceil}F by ≥2°F (MISS_OVER)"
            if floor is not None and peak <= floor - 2:
                return True, f"peak {peak}F broke floor {floor}F by ≥2°F (MISS_UNDER)"

    return False, None


def open_paper_position(
    book: dict,
    p: dict,
    station: str,
    fill_temp: float,
    fill_time: str | None,
    pavlov: dict | None = None,
    kalshi: dict | None = None,
    actual_high: float | None = None,
) -> dict:
    # Price priority: live Kalshi ask (best real fill), then Pavlov box cost,
    # then PDF box cost, then conservative default.
    selection = select_kalshi_market(p, kalshi, p["city"], actual_high=actual_high)
    km = selection.get("market")
    if km and km.get("yes_ask_cents") is not None:
        box_cost = km["yes_ask_cents"]
        ticker = km.get("ticker")
        price_source = "kalshi_ask"
    else:
        card = pavlov_card_for(pavlov, p["city"])
        box_cost = (card or {}).get("box_cost_cents") or p.get("kalshi_box_cost_cents") or 75
        ticker = None
        price_source = "pavlov" if card and card.get("box_cost_cents") else "default"
    pos = {
        "city": p["city"],
        "station": station,
        "kalshi_ticker": ticker,
        "box_floor_f": p.get("box_floor_f"),
        "box_ceiling_f": p.get("box_ceiling_f"),
        "size_dollars": p.get("size_dollars") or 0.0,
        "pdf_v7_confidence": p.get("pdf_v7_confidence"),
        "expected_margin_cents": p.get("expected_margin_cents"),
        "fill_price_cents": box_cost,
        "fill_price_source": price_source,
        "leg_selection_method": selection.get("method"),
        "fill_temp_f": fill_temp,
        "fill_time": fill_time or datetime.now().isoformat(timespec="seconds"),
        "opened_at_run": datetime.now().isoformat(timespec="seconds"),
        "entry_trigger": p.get("entry_trigger"),
        "exit_trigger": p.get("exit_trigger"),
        "status": "OPEN",
        "events": [
            {
                "ts": datetime.now().isoformat(timespec="seconds"),
                "type": "OPEN",
                "note": f"trigger met at station {station} = {fill_temp}°F",
            }
        ],
    }
    book["open_positions"].append(pos)
    return pos


def close_paper_position(book: dict, pos: dict, reason: str, exit_temp: float | None) -> None:
    pos["status"] = "CLOSED"
    pos["exit_time"] = datetime.now().isoformat(timespec="seconds")
    pos["exit_temp_f"] = exit_temp
    pos["exit_reason"] = reason

    # Mark-to-market P/L estimate. Real settlement only happens at end-of-day
    # when Kalshi resolves the box. We give an *estimated* P/L based on whether
    # the peak is currently inside or outside the box.
    floor = pos.get("box_floor_f")
    ceil = pos.get("box_ceiling_f")
    fill = pos.get("fill_price_cents", 75)
    size = pos.get("size_dollars", 0.0)
    contracts = round(size * 100 / max(fill, 1))  # whole contracts

    pl: float = 0.0
    if exit_temp is not None and floor is not None and ceil is not None:
        if floor <= exit_temp <= ceil:
            # Still inside box at close — assume settles HIT at 100¢
            payout_cents = 100 - fill
            pl = contracts * payout_cents / 100.0
        else:
            # Outside box — assume settles MISS (lose the fill cost)
            pl = -size

    pos["estimated_pl_dollars"] = round(pl, 2)
    pos["contracts"] = contracts
    pos["events"].append(
        {
            "ts": pos["exit_time"],
            "type": "CLOSE",
            "note": f"{reason} · est P/L ${pl:+.2f}",
        }
    )

    book["closed_positions"].append(pos)
    book["open_positions"] = [p for p in book["open_positions"] if p is not pos]
    book["realized_pl_dollars"] = round(book["realized_pl_dollars"] + pl, 2)
    book["kill_switch_remaining_dollars"] = round(
        DAILY_MAX_LOSS + min(0, book["realized_pl_dollars"]), 2
    )


def kill_switch_active(book: dict) -> bool:
    return book.get("realized_pl_dollars", 0.0) <= -DAILY_MAX_LOSS


def main() -> int:
    decisions = load_json(today_dir() / "decisions.json")
    forecast = load_json(today_dir() / "forecast-check.json")
    pavlov = load_json(today_dir() / "pavlov-scan.json")  # may be None if not generated yet
    kalshi = load_json(today_dir() / "kalshi-prices.json")  # live Kalshi bid/ask
    if not decisions or not forecast:
        print("[skip] no decisions.json or forecast-check.json today")
        return 0

    book = load_book()
    if kill_switch_active(book):
        print(f"[kill] daily max loss hit; no new positions today")
        save_book(book)
        return 0

    # Map matrix actions per city for exit checks
    matrix_by_city = {p["city"]: p["action"] for p in decisions.get("positions", [])}

    # ----- 0) Record price tape for every open position using LIVE Kalshi data -----
    for pos in book["open_positions"]:
        km = None
        if pos.get("kalshi_ticker"):
            km = (kalshi.get("by_ticker") or {}).get(pos["kalshi_ticker"])
        if not km:
            km = kalshi_market_for(kalshi, pos["city"], pos.get("box_floor_f"), pos.get("box_ceiling_f"))
        card = pavlov_card_for(pavlov, pos["city"])
        if km:
            append_price_tape(
                pos["city"],
                km.get("yes_ask_cents"),
                None,
                (card or {}).get("actual_high_f"),
            )
            pos["kalshi_ticker"] = pos.get("kalshi_ticker") or km.get("ticker")
            pos["current_yes_bid_cents"] = km.get("yes_bid_cents")
            pos["current_yes_ask_cents"] = km.get("yes_ask_cents")
            pos["current_last_price_cents"] = km.get("last_price_cents")
            pos["current_volume_24h"] = km.get("recent_volume")
            pos["previous_day_price_cents"] = km.get("previous_day_price_cents")
        elif card:
            append_price_tape(
                pos["city"],
                card.get("box_cost_cents"),
                card.get("mkt_implied_f"),
                card.get("actual_high_f"),
            )
            pos["current_box_cost_cents"] = card.get("box_cost_cents")
            pos["current_mkt_implied_f"] = card.get("mkt_implied_f")
            pos["current_actual_high_f"] = card.get("actual_high_f")

    # ----- 1) Exit logic for open positions -----
    for pos in list(book["open_positions"]):
        should_exit, reason = check_exit_for_open_position(
            pos, forecast, matrix_by_city.get(pos["city"])
        )
        if should_exit:
            obs_data = station_obs_for(forecast, pos.get("station") or "")
            exit_temp = None
            if obs_data:
                exit_temp = (obs_data.get("station_obs") or {}).get("peak_so_far_f")
            print(f"[close] {pos['city']} — {reason}")
            close_paper_position(book, pos, reason, exit_temp)

    # ----- 2) Entry logic for matrix ENTERs not yet in book -----
    open_cities = {p["city"] for p in book["open_positions"]}
    closed_cities = {p["city"] for p in book["closed_positions"]}
    for p in decisions.get("positions", []):
        if p.get("action") != "ENTER":
            continue
        city = p.get("city")
        if city in open_cities or city in closed_cities:
            continue
        trigger = parse_entry_trigger(p.get("entry_trigger") or "")
        if not trigger:
            print(f"[skip] {city} — could not parse entry trigger")
            continue
        triggered, temp, ts = is_entry_triggered(
            forecast, trigger["station"], trigger["threshold_f"]
        )
        if triggered:
            card = pavlov_card_for(pavlov, city)
            city_data = (forecast.get("cities") or {}).get(city, {})
            cons = city_data.get("consensus_peak_f") or {}
            actual_high = cons.get("median_f") or (card or {}).get("actual_high_f") or temp
            selection = select_kalshi_market(p, kalshi, city, actual_high=actual_high)
            km = selection.get("market")
            if km and km.get("yes_ask_cents") is not None:
                cost_note = f" @ Kalshi ask {km.get('yes_ask_cents')}¢ ({km.get('ticker')})"
            elif card and card.get("box_cost_cents"):
                cost_note = f" @ Pavlov {card['box_cost_cents']}¢"
            else:
                cost_note = " (no live price; using default)"
            print(
                f"[open ] {city} @ {temp}°F (station {trigger['station']} "
                f">= {trigger['threshold_f']}°F){cost_note}"
            )
            open_paper_position(book, p, trigger["station"], temp or 0.0, ts,
                                pavlov, kalshi, actual_high=actual_high)
        else:
            print(
                f"[wait ] {city} entry not yet met "
                f"(station {trigger['station']}={temp}°F < {trigger['threshold_f']}°F)"
            )

    save_book(book)

    n_open = len(book["open_positions"])
    n_closed = len(book["closed_positions"])
    pl = book["realized_pl_dollars"]
    print(f"[done] open={n_open} closed={n_closed} realized_pl=${pl:+.2f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
