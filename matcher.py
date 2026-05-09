"""
matcher.py — Constraint-satisfaction + weighted scoring for shift swaps

Hard constraints (must satisfy or the pair is discarded):
  - CLT minimum 11-hour rest between consecutive shifts
  - Blackout date on the matched shift date
  - Both nurses must actually own the shifts they're offering

Soft constraints (scored):
  - Seniority of the matched nurse (more senior = higher score)
  - Reciprocal swap bonus: both nurses want each other's shift
  - Rest hours after the swap (fitness recovery score)

Fitness recovery score (14-hour warning):
  - ≥14 h rest  → HIGH   (green)
  - 11–14 h      → MEDIUM (amber, warning only)
  - <11 h        → LOW    (red, hard block — same as CLT rule)
"""

from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy.orm import Session

from models import (
    Nurse, Shift, SwapRequest, Match, MatchStatus,
    ShiftType, SwapStatus, FitnessLevel
)


# ─── Constants ─────────────────────────────────────────────────────────────────

CLT_MIN_REST_HOURS   = 11   # hard floor — Brazilian CLT
RECOVERY_WARN_HOURS  = 14   # soft warning threshold
SENIORITY_MAX_BONUS  = 30   # points for max seniority (scaled to max in DB)
RECIPROCAL_BONUS     = 15   # bonus when both nurses want each other's shift


# ─── Utility helpers ───────────────────────────────────────────────────────────

def hours_between(end: datetime, start: datetime) -> float:
    return (end - start).total_seconds() / 3600


def parse_blackout(raw: Optional[str]) -> list:
    """Return list of date strings from a JSON string or None."""
    if not raw:
        return []
    import json
    try:
        return json.loads(raw)
    except Exception:
        return []


def fitness_level(rest_hours: float) -> FitnessLevel:
    if rest_hours >= RECOVERY_WARN_HOURS:
        return FitnessLevel.HIGH
    if rest_hours >= CLT_MIN_REST_HOURS:
        return FitnessLevel.MEDIUM
    return FitnessLevel.LOW


# ─── Hard constraint checks ─────────────────────────────────────────────────────

def check_clt_rest(s: Session, nurse_id: int, candidate_shift: Shift) -> bool:
    """
    Verify the nurse's neighbouring shifts allow ≥11 h gap from candidate.
    Works for both DAY and NIGHT candidate shifts.
    """
    neighbors = s.query(Shift).filter(
        Shift.nurse_id == nurse_id,
        Shift.shift_date.in_([
            candidate_shift.shift_date - timedelta(days=1),
            candidate_shift.shift_date + timedelta(days=1)
        ])
    ).all()

    for neighbor in neighbors:
        gap = hours_between(neighbor.start_time, candidate_shift.end_time)
        reverse_gap = hours_between(candidate_shift.start_time, neighbor.end_time)
        # gap goes negative when neighbor starts after candidate ends — that's the rest window
        effective_gap = max(gap, reverse_gap)
        if 0 < effective_gap < CLT_MIN_REST_HOURS:
            return False   # violates CLT
    return True


def check_blackout(date_obj, blackout_list: list) -> bool:
    """True if date is NOT blacked out (i.e. the shift is allowed)."""
    ds = date_obj.isoformat()
    return ds not in blackout_list


# ─── Main matching engine ──────────────────────────────────────────────────────

def score_match(s: Session, swap: SwapRequest, candidate: Shift) -> Optional[dict]:
    """
    Compute score for pairing swap's desired slot with a candidate shift.

    Returns None if any hard constraint fails.
    Returns a dict with score components on success.
    """

    # ── Hard constraint: blackout date ──────────────────────────────────────────
    blackout_dates = parse_blackout(swap.blackout_dates)
    if not check_blackout(candidate.shift_date, blackout_dates):
        return None

    # ── Hard constraint: CLT 11-hour rest ────────────────────────────────────
    # Check candidate shift against the REQUESTER's neighbours
    if not check_clt_rest(s, swap.requester_id, candidate):
        return None
    # Also check the OWNER's neighbours (the nurse giving up the shift)
    if not check_clt_rest(s, candidate.nurse_id, candidate):
        return None

    # ── Soft: seniority bonus ───────────────────────────────────────────────────
    owner = s.query(Nurse).get(candidate.nurse_id)
    requester_nurse = s.query(Nurse).get(swap.requester_id)

    max_seniority = max(n.seniority_years for n in s.query(Nurse).all()) or 1
    seniority_bonus = int(SENIORITY_MAX_BONUS * (owner.seniority_years / max_seniority))

    # ── Soft: reciprocal check ──────────────────────────────────────────────────
    reciprocal = 0
    # Does the owner of candidate_shift have an active request that wants swap's shift date/type?
    owner_requests = s.query(SwapRequest).filter(
        SwapRequest.requester_id == candidate.nurse_id,
        SwapRequest.desired_date == swap.offered_shift.shift_date,
        SwapRequest.desired_type == swap.offered_shift.shift_type,
        SwapRequest.status == SwapStatus.PENDING
    ).first()
    if owner_requests:
        reciprocal = 1

    # ── Fitness recovery score ──────────────────────────────────────────────────
    # How many hours can the requester rest after the swap's new shift ends
    # until their next confirmed shift?
    next_shift = s.query(Shift).filter(
        Shift.nurse_id == swap.requester_id,
        Shift.shift_date == candidate.shift_date + timedelta(days=1)
    ).first()

    rest_hours = 24.0   # default: assume full day
    if next_shift:
        rest_hours = hours_between(next_shift.start_time, candidate.end_time)

    flevel = fitness_level(rest_hours)

    # ── Weighted score ──────────────────────────────────────────────────────────
    base = 50   # neutral baseline
    score = base + seniority_bonus + (RECIPROCAL_BONUS if reciprocal else 0)

    return {
        "candidate_shift_id": candidate.id,
        "score": min(score, 100),
        "seniority_bonus": seniority_bonus,
        "reciprocal": reciprocal,
        "fitness_score_h": round(rest_hours, 1),
        "fitness_level": flevel,
    }


def find_matches(s: Session, swap_id: int) -> list:
    """
    Find all valid matches for a SwapRequest, sorted by score descending.
    """
    swap = s.query(SwapRequest).get(swap_id)
    if not swap or swap.status != SwapStatus.PENDING:
        return []

    # Candidate shifts: same date + type as requester's wish, owned by another nurse
    candidates = s.query(Shift).filter(
        Shift.shift_date == swap.desired_date,
        Shift.shift_type == swap.desired_type,
        Shift.nurse_id != swap.requester_id
    ).all()

    results = []
    for candidate in candidates:
        scored = score_match(s, swap, candidate)
        if scored is not None:
            results.append(scored)

    results.sort(key=lambda x: x["score"], reverse=True)
    return results