"""Shared Kalshi leg selection for paper and live execution."""

from __future__ import annotations

import math


def _f(v) -> float | None:
    if v is None:
        return None
    try:
        return float(v)
    except Exception:
        return None


def box_candidates(kalshi: dict | None, city: str,
                   box_floor: float | None, box_ceiling: float | None) -> list[dict]:
    """Return B-markets fully inside Maxwell's published box."""
    bf = _f(box_floor)
    bc = _f(box_ceiling)
    if not kalshi or bf is None or bc is None:
        return []
    city_data = (kalshi.get("by_city") or {}).get(city) or {}
    out: list[dict] = []
    for m in city_data.get("markets") or []:
        if m.get("strike_type") != "between":
            continue
        floor = _f(m.get("floor_strike"))
        cap = _f(m.get("cap_strike"))
        if floor is None or cap is None:
            continue
        if floor >= bf and cap <= bc:
            out.append(m)
    return out


def box_favorite(kalshi: dict | None, city: str,
                 box_floor: float | None, box_ceiling: float | None) -> dict | None:
    candidates = box_candidates(kalshi, city, box_floor, box_ceiling)
    if not candidates:
        return None
    return max(candidates, key=lambda m: m.get("yes_ask_cents") or 0)


def _market_resolution_high(probe_f: float | None) -> int | None:
    """Map forecast/provider decimals to the integer high Kalshi settles."""
    if probe_f is None:
        return None
    return int(math.floor(probe_f + 0.5))


def _find_containing(candidates: list[dict], probe_f: float | None) -> dict | None:
    if probe_f is None:
        return None
    probe = _market_resolution_high(probe_f)
    for m in candidates:
        floor = _f(m.get("floor_strike"))
        cap = _f(m.get("cap_strike"))
        if floor is not None and cap is not None and probe is not None and floor <= probe <= cap:
            return m
    return None


def pdf_target(decision: dict) -> float | None:
    pdf_nws = _f(decision.get("pdf_nws_f"))
    pdf_om = _f(decision.get("pdf_om_f"))
    if pdf_nws is not None and pdf_om is not None:
        return (pdf_nws + pdf_om) / 2
    return pdf_nws if pdf_nws is not None else pdf_om


def maxwell_primary_leg(decision: dict) -> tuple[float | None, float | None]:
    return (
        _f(decision.get("momentum_primary_leg_floor_f")),
        _f(decision.get("momentum_primary_leg_ceiling_f")),
    )


def maxwell_alt_leg(decision: dict) -> tuple[float | None, float | None]:
    return (
        _f(decision.get("momentum_alt_leg_floor_f")),
        _f(decision.get("momentum_alt_leg_ceiling_f")),
    )


def select_kalshi_market(decision: dict, kalshi: dict | None, city: str,
                         actual_high: float | None = None) -> dict:
    """Select the exact B-market both paper and live should use.

    Priority:
    1. Leg containing current consensus/actual high.
    2. Maxwell's extracted momentum primary leg.
    3. Leg containing Maxwell's NWS/OM target.
    4. Upper-60% fallback.
    5. Upper-middle fallback.
    """
    bf = decision.get("box_floor_f")
    bc = decision.get("box_ceiling_f")
    candidates = box_candidates(kalshi, city, bf, bc)
    market = None
    method = None

    if (m := _find_containing(candidates, _f(actual_high))):
        market, method = m, "actual_high"

    mp_floor, mp_cap = maxwell_primary_leg(decision)
    if market is None and mp_floor is not None and mp_cap is not None:
        for m in candidates:
            if _f(m.get("floor_strike")) == mp_floor and _f(m.get("cap_strike")) == mp_cap:
                market = m
                method = "maxwell_momentum_primary"
                break

    target = pdf_target(decision)
    if market is None:
        if (m := _find_containing(candidates, target)):
            market, method = m, "pdf_target"
        else:
            bf_f = _f(bf)
            bc_f = _f(bc)
            probe = None if bf_f is None or bc_f is None else bf_f + (bc_f - bf_f) * 0.6
            if (m := _find_containing(candidates, probe)):
                market, method = m, "upper_60pct"
            elif candidates:
                by_floor = sorted(candidates, key=lambda x: _f(x.get("floor_strike")) or -999)
                market = by_floor[len(by_floor) // 2]
                method = "upper_middle"

    return {
        "market": market,
        "method": method,
        "candidates": candidates,
        "actual_high": _f(actual_high),
        "pdf_target": target,
        "maxwell_leg": (
            f"{int(mp_floor)}-{int(mp_cap)}"
            if mp_floor is not None and mp_cap is not None else None
        ),
    }
