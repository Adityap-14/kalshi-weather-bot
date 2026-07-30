"""
decision_matrix.py

Deterministic scoring for each position. Same inputs → same output every run.
LLM extracts structured fields from the PDF; this module decides ENTER/WATCH/SKIP.

Score formula:
    score = PDF V7 confidence + sum(live-drift penalties)

Action by score vs Maxwell's published margin-tier threshold:
    score >= threshold              -> ENTER
    threshold-5 <= score < threshold -> WATCH
    score < threshold-5             -> SKIP

Hard-block conditions short-circuit to SKIP regardless of score (Pavlov REMOVED,
peak >= 2°F outside box, PDF explicit BLOCKED).
"""

from dataclasses import dataclass, field
from typing import Literal

Action = Literal["ENTER", "WATCH", "SKIP", "HARD_BLOCK"]
MarginTier = Literal["EXCELLENT", "GOOD", "ACCEPTABLE", "FRAGILE"]

# Maxwell's published entry thresholds, by margin tier (confirmed by 20-PDF audit 5/20).
# EXCELLENT picks have the widest margin (≥40¢) — Maxwell accepts lower V12
# confidence (88%) because the margin is wide enough to absorb 1°F source error.
TIER_THRESHOLDS: dict[str, int] = {
    "EXCELLENT": 88,
    "GOOD": 92,
    "ACCEPTABLE": 95,
    "FRAGILE": 97,
}
WATCH_WINDOW = 5  # within N points of threshold = WATCH


@dataclass
class LiveSignals:
    """Everything the matrix needs to know that isn't in the PDF itself."""

    nws_gap_f: float | None = None         # |live NWS - PDF NWS|
    om_gap_f: float | None = None          # |live OM - PDF OM|
    peak_so_far_f: float | None = None     # station's peak temperature today
    box_floor_f: float | None = None
    box_ceiling_f: float | None = None
    hourly_next_6h_max_f: float | None = None
    pavlov_status: str | None = None       # "RECOMMENDED", "REMOVED", etc.
    pdf_status: str | None = None          # "APPROVED", "BLOCKED", "AUTO-PASS"...
    slack_alert_affects_city: bool = False
    peak_past: bool = False                # True if peak heating is done (afternoon, cooling)
    consecutive_misses: int = 0            # A6 Recent Miss Watch — N prior days city missed in a row


@dataclass
class ScoreLine:
    label: str
    delta: float


@dataclass
class MatrixDecision:
    city: str
    pdf_v7_confidence: float
    margin_tier: MarginTier
    threshold: int
    score: float
    breakdown: list[ScoreLine] = field(default_factory=list)
    action: Action = "SKIP"
    hard_block_reason: str | None = None

    def to_dict(self) -> dict:
        return {
            "city": self.city,
            "pdf_v7_confidence": self.pdf_v7_confidence,
            "margin_tier": self.margin_tier,
            "threshold": self.threshold,
            "score": round(self.score, 1),
            "action": self.action,
            "hard_block_reason": self.hard_block_reason,
            "breakdown": [{"label": b.label, "delta": b.delta} for b in self.breakdown],
        }


def score_position(
    city: str,
    pdf_v7_confidence: float,
    margin_tier: MarginTier,
    signals: LiveSignals,
) -> MatrixDecision:
    """Pure function: same inputs always produce the same MatrixDecision."""
    threshold = TIER_THRESHOLDS.get(margin_tier, 95)
    score = float(pdf_v7_confidence)
    breakdown: list[ScoreLine] = [ScoreLine(f"PDF V7 base ({margin_tier})", score)]

    # ---- Hard blocks short-circuit ----
    if (signals.pdf_status or "").upper() in {"BLOCKED", "AUTO-PASS", "AUTOPASS"}:
        return MatrixDecision(
            city=city, pdf_v7_confidence=pdf_v7_confidence,
            margin_tier=margin_tier, threshold=threshold, score=score,
            breakdown=breakdown, action="HARD_BLOCK",
            hard_block_reason=f"PDF explicitly {signals.pdf_status}",
        )
    if (signals.pavlov_status or "").upper() == "REMOVED":
        return MatrixDecision(
            city=city, pdf_v7_confidence=pdf_v7_confidence,
            margin_tier=margin_tier, threshold=threshold, score=score,
            breakdown=breakdown, action="HARD_BLOCK",
            hard_block_reason="Pavlov REMOVED",
        )
    if signals.peak_so_far_f is not None:
        # Ceiling overshoot locks regardless of time — high temp can only stay
        # or go up, so once peak > ceiling+2 the day's high is overshot for good.
        if (signals.box_ceiling_f is not None
                and signals.peak_so_far_f >= signals.box_ceiling_f + 2):
            return MatrixDecision(
                city=city, pdf_v7_confidence=pdf_v7_confidence,
                margin_tier=margin_tier, threshold=threshold, score=score,
                breakdown=breakdown, action="HARD_BLOCK",
                hard_block_reason=(
                    f"peak_so_far {signals.peak_so_far_f}°F is "
                    f">=2°F above box ceiling {signals.box_ceiling_f}°F (overshot)"
                ),
            )
        # Floor undershoot ONLY locks if peak heating is past. In the morning,
        # peak_so_far being below the box is normal — the day hasn't heated yet.
        if (signals.box_floor_f is not None
                and signals.peak_so_far_f <= signals.box_floor_f - 2
                and signals.peak_past):
            return MatrixDecision(
                city=city, pdf_v7_confidence=pdf_v7_confidence,
                margin_tier=margin_tier, threshold=threshold, score=score,
                breakdown=breakdown, action="HARD_BLOCK",
                hard_block_reason=(
                    f"peak_so_far {signals.peak_so_far_f}°F is "
                    f">=2°F below box floor {signals.box_floor_f}°F AND peak past — won't reach"
                ),
            )

    # ---- NWS source drift ----
    if signals.nws_gap_f is not None:
        if signals.nws_gap_f > 4:
            breakdown.append(ScoreLine(f"NWS drift {signals.nws_gap_f}°F (>4)", -6))
            score -= 6
        elif signals.nws_gap_f > 2:
            breakdown.append(ScoreLine(f"NWS drift {signals.nws_gap_f}°F (>2)", -3))
            score -= 3

    # ---- OM source drift ----
    if signals.om_gap_f is not None:
        if signals.om_gap_f > 4:
            breakdown.append(ScoreLine(f"OM drift {signals.om_gap_f}°F (>4)", -6))
            score -= 6
        elif signals.om_gap_f > 2:
            breakdown.append(ScoreLine(f"OM drift {signals.om_gap_f}°F (>2)", -3))
            score -= 3

    # ---- Peak vs box (soft penalties; hard blocks handled above) ----
    # Floor undershoot soft penalty: ONLY apply if peak_past is True.
    # Morning peak_so_far is naturally below floor for hot-city plays — that
    # doesn't mean the box won't hit, it means temp hasn't risen yet.
    # Without this guard, Austin/Houston get auto-HARD_BLOCKed at 9 AM
    # because the -3 penalty stacks below the compound-penalty floor.
    if (signals.peak_so_far_f is not None
            and signals.box_floor_f is not None
            and signals.peak_so_far_f < signals.box_floor_f
            and signals.peak_past):
        breakdown.append(ScoreLine(
            f"peak {signals.peak_so_far_f}°F under floor {signals.box_floor_f}°F (peak past)",
            -3,
        ))
        score -= 3
    # Ceiling overshoot fires anytime — temp can only stay or go up.
    if (signals.peak_so_far_f is not None
            and signals.box_ceiling_f is not None
            and signals.peak_so_far_f > signals.box_ceiling_f):
        breakdown.append(ScoreLine(
            f"peak {signals.peak_so_far_f}°F over ceiling {signals.box_ceiling_f}°F",
            -4,
        ))
        score -= 4

    # ---- Hourly next-6h forecast vs box ----
    if (signals.hourly_next_6h_max_f is not None
            and signals.box_floor_f is not None
            and signals.box_ceiling_f is not None):
        h = signals.hourly_next_6h_max_f
        if h < signals.box_floor_f or h > signals.box_ceiling_f:
            breakdown.append(ScoreLine(
                f"hourly next-6h max {h}°F outside box "
                f"{signals.box_floor_f}-{signals.box_ceiling_f}°F",
                -5,
            ))
            score -= 5

    # ---- Slack alert ----
    if signals.slack_alert_affects_city:
        breakdown.append(ScoreLine("Slack rescan alert affects city", -2))
        score -= 2

    # ---- KOKC −5% standing correction ----
    # Maxwell's documented standing rule (19 PDF mentions): OKC's NWS forecast
    # historically overshoots actual peak. Apply -5 confidence penalty.
    # Per Maxwell's V7+ protocol — uniform across all OKC picks.
    if city == "OKC":
        breakdown.append(ScoreLine("KOKC -5% standing correction", -5))
        score -= 5

    # ---- A6 Recent Miss Watch ----
    # Maxwell introduced A6 on 5/19 after Atlanta missed 2 days in a row in
    # opposite directions. Maxwell himself still ENTERs A6-flagged cities at
    # reduced sizing (ACCEPTABLE tier). We mirror that by applying a -5
    # penalty: enough to demote an EXCELLENT/GOOD pick toward WATCH if
    # margin is thin, but not so harsh as to skip every flagged pick.
    # 3+ consecutive misses → escalate to -10 (effectively skip).
    if signals.consecutive_misses >= 3:
        breakdown.append(ScoreLine(
            f"A6 recent-miss watch ({signals.consecutive_misses} prior misses)",
            -10,
        ))
        score -= 10
    elif signals.consecutive_misses >= 2:
        breakdown.append(ScoreLine(
            f"A6 recent-miss watch ({signals.consecutive_misses} prior misses)",
            -5,
        ))
        score -= 5

    # ---- Compound penalty floor ----
    # If LIVE PENALTIES brought us 15+ below threshold, HARD_BLOCK — live signals
    # actively reject this pick. But if Maxwell's V7 base ITSELF starts below
    # threshold-15, that's his choice (sub-threshold FLAGGED inclusion at 1%);
    # do NOT override that — let it carry as WATCH/SKIP and allow anchor EV
    # override to handle it.
    penalty_applied = float(pdf_v7_confidence) - score  # positive = penalties subtracted
    if score <= threshold - 15 and penalty_applied >= 5:
        return MatrixDecision(
            city=city, pdf_v7_confidence=pdf_v7_confidence,
            margin_tier=margin_tier, threshold=threshold, score=score,
            breakdown=breakdown, action="HARD_BLOCK",
            hard_block_reason=f"score {score:.1f} >= 15 below threshold {threshold}",
        )

    # ---- Final action ----
    if score >= threshold:
        action: Action = "ENTER"
    elif score >= threshold - WATCH_WINDOW:
        action = "WATCH"
    else:
        action = "SKIP"

    return MatrixDecision(
        city=city,
        pdf_v7_confidence=pdf_v7_confidence,
        margin_tier=margin_tier,
        threshold=threshold,
        score=score,
        breakdown=breakdown,
        action=action,
    )


def explain_breakdown(decision: MatrixDecision) -> str:
    """One-line human-readable breakdown for logs / dashboard."""
    parts = [f"start {decision.breakdown[0].delta:.0f}"] if decision.breakdown else []
    for line in decision.breakdown[1:]:
        sign = "+" if line.delta >= 0 else ""
        parts.append(f"{sign}{line.delta:.0f} ({line.label})")
    parts.append(f"= {decision.score:.0f} vs threshold {decision.threshold}")
    return " ".join(parts)


if __name__ == "__main__":
    # Smoke test
    sig = LiveSignals(
        nws_gap_f=1, om_gap_f=2.5,
        peak_so_far_f=88, box_floor_f=90, box_ceiling_f=93,
        hourly_next_6h_max_f=89,
        pavlov_status="RECOMMENDED", pdf_status="APPROVED",
    )
    d = score_position("OKC", 98, "GOOD", sig)
    print(d.to_dict())
    print(explain_breakdown(d))
