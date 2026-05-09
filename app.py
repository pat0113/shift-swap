"""
app.py — Flask API for Nurse Shift Swap System

Endpoints
─────────
POST /request_swap          Submit a new swap request
GET  /view_matches/<id>    List ranked matches for a swap request
POST /confirm_swap         Confirm a specific match (mutual sign-off)
POST /nurses               Create a nurse record
POST /shifts               Create a shift record (admin / seeding)
GET  /health               Liveness check
"""

import os
from datetime import datetime, date
from functools import wraps

from flask import Flask, request, jsonify
from sqlalchemy.exc import IntegrityError

from models import (
    init_db, Session, Nurse, Shift, SwapRequest, Match,
    ShiftType, SwapStatus, MatchStatus, FitnessLevel
)
from matcher import find_matches, score_match, RECIPROCAL_BONUS
import notifier

# Load Maton key from env (also written to ~/.openclaw/maton_key.json by setup)
MATON_KEY = os.environ.get(
    "MATON_API_KEY",
    os.environ.get("MATON_API_KEY_FILE", "")
)
if not MATON_KEY and os.path.exists(os.path.expanduser("~/.openclaw/maton_key.json")):
    import json
    with open(os.path.expanduser("~/.openclaw/maton_key.json")) as f:
        MATON_KEY = json.load(f).get("key", "")

notifier.MATON_KEY = MATON_KEY

app = Flask(__name__)


# ─── JSON helpers ───────────────────────────────────────────────────────────────

def serialise_shift(shift: Shift) -> dict:
    return {
        "id": shift.id,
        "nurse_id": shift.nurse_id,
        "date": shift.shift_date.isoformat(),
        "type": shift.shift_type.value,
        "start": shift.start_time.isoformat(),
        "end": shift.end_time.isoformat(),
    }


def serialise_nurse(nurse: Nurse) -> dict:
    return {
        "id": nurse.id,
        "name": nurse.name,
        "email": nurse.email,
        "seniority_years": nurse.seniority_years,
        "unit": nurse.unit,
    }


# ─── Error wrapper ─────────────────────────────────────────────────────────────

def error(msg: str, status: int = 400):
    return jsonify({"error": msg}), status


def require_json(f):
    @wraps(f)
    def wrapped(*args, **kwargs):
        if not request.is_json:
            return error("Content-Type: application/json required", 415)
        return f(*args, **kwargs)
    return wrapped


# ─── Endpoints ─────────────────────────────────────────────────────────────────

@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok", "ts": datetime.utcnow().isoformat()})


# ── POST /request_swap ──────────────────────────────────────────────────────

@app.route("/request_swap", methods=["POST"])
@require_json
def request_swap():
    body = request.json

    required = ["requester_id", "offered_shift_id",
                "desired_date", "desired_type"]
    missing = [k for k in required if k not in body]
    if missing:
        return error(f"Missing fields: {missing}")

    try:
        desired_type = ShiftType(body["desired_type"])
    except ValueError:
        return error(f"desired_type must be 'day' or 'night'")

    s = Session()
    try:
        # Validate nurse and offered shift exist
        requester = s.query(Nurse).get(body["requester_id"])
        if not requester:
            return error(f"Nurse id={body['requester_id']} not found", 404)

        offered = s.query(Shift).get(body["offered_shift_id"])
        if not offered:
            return error(f"Shift id={body['offered_shift_id']} not found", 404)

        # Parse blackout dates
        blackout = body.get("blackout_dates", [])
        if isinstance(blackout, list):
            import json
            blackout_str = json.dumps(blackout)
        else:
            blackout_str = blackout or "[]"

        swap = SwapRequest(
            requester_id=body["requester_id"],
            offered_shift_id=body["offered_shift_id"],
            desired_date=date.fromisoformat(body["desired_date"]),
            desired_type=desired_type,
            blackout_dates=blackout_str,
            notes=body.get("notes", ""),
        )
        s.add(swap)
        s.commit()

        # Run matching immediately
        matches = find_matches(s, swap.id)
        saved_matches = []
        for m in matches:
            candidate_shift = s.query(Shift).get(m["candidate_shift_id"])
            match = Match(
                swap_request_id=swap.id,
                matched_shift_id=candidate_shift.id,
                score=m["score"],
                seniority_bonus=m["seniority_bonus"],
                reciprocal=m["reciprocal"],
                fitness_score_h=m["fitness_score_h"],
                fitness_level=m["fitness_level"],
            )
            s.add(match)
            saved_matches.append(match)

        s.commit()

        # Notify on matches
        if saved_matches:
            for match in saved_matches:
                notifier.notify_matched(
                    requester_email=requester.email,
                    requester_name=requester.name,
                    match_date=body["desired_date"],
                    shift_type=body["desired_type"],
                    score=match.score,
                    fitness_level=match.fitness_level.value,
                    fitness_h=match.fitness_score_h,
                )
                # If reciprocal, alert the other nurse too
                if match.reciprocal:
                    partner_nurse = s.query(Nurse).get(candidate_shift.nurse_id)
                    if partner_nurse:
                        notifier.notify_reciprocal(
                            requester_email=partner_nurse.email,
                            requester_name=partner_nurse.name,
                            partner_name=requester.name,
                            date=body["desired_date"],
                        )

        response = {
            "swap_id": swap.id,
            "status": swap.status.value,
            "matches_count": len(saved_matches),
        }
        return jsonify(response), 201

    except Exception as exc:
        s.rollback()
        return error(str(exc), 500)
    finally:
        s.close()


# ── GET /view_matches/<swap_id> ──────────────────────────────────────────────

@app.route("/view_matches/<int:swap_id>", methods=["GET"])
def view_matches(swap_id: int):
    s = Session()
    try:
        swap = s.query(SwapRequest).get(swap_id)
        if not swap:
            return error("Swap request not found", 404)

        # Re-score on the fly to reflect any state changes
        fresh = find_matches(s, swap_id)
        if not fresh:
            # Fall back to stored matches
            stored = s.query(Match).filter(Match.swap_request_id == swap_id)\
                                   .order_by(Match.score.desc()).all()
            if not stored:
                return jsonify({"swap_id": swap_id, "matches": [], "count": 0})

            matches_out = []
            for m in stored:
                cand = s.query(Shift).get(m.matched_shift_id)
                owner = s.query(Nurse).get(cand.nurse_id)
                matches_out.append({
                    "match_id": m.id,
                    "shift_id": m.matched_shift_id,
                    "score": m.score,
                    "seniority_bonus": m.seniority_bonus,
                    "reciprocal": bool(m.reciprocal),
                    "fitness_score_h": m.fitness_score_h,
                    "fitness_level": m.fitness_level.value,
                    "status": m.status.value,
                    "shift_date": cand.shift_date.isoformat(),
                    "shift_type": cand.shift_type.value,
                    "owner_name": owner.name,
                })
            return jsonify({"swap_id": swap_id, "matches": matches_out, "count": len(matches_out)})

        # Fresh scoring results
        out = []
        for item in fresh:
            cand = s.query(Shift).get(item["candidate_shift_id"])
            owner = s.query(Nurse).get(cand.nurse_id)
            out.append({
                "score": item["score"],
                "seniority_bonus": item["seniority_bonus"],
                "reciprocal": bool(item["reciprocal"]),
                "fitness_score_h": item["fitness_score_h"],
                "fitness_level": item["fitness_level"].value,
                "shift_id": cand.id,
                "shift_date": cand.shift_date.isoformat(),
                "shift_type": cand.shift_type.value,
                "owner_name": owner.name,
            })
        return jsonify({"swap_id": swap_id, "matches": out, "count": len(out)})
    finally:
        s.close()


# ── POST /confirm_swap ───────────────────────────────────────────────────────

@app.route("/confirm_swap", methods=["POST"])
@require_json
def confirm_swap():
    body = request.json
    required = ["match_id"]
    missing = [k for k in required if k not in body]
    if missing:
        return error(f"Missing fields: {missing}")

    s = Session()
    try:
        match = s.query(Match).get(body["match_id"])
        if not match:
            return error("Match not found", 404)
        if match.status != MatchStatus.PENDING:
            return error(f"Match already {match.status.value}")

        # Find the corresponding reciprocal match (the other direction)
        swap = s.query(SwapRequest).get(match.swap_request_id)
        candidate_shift = s.query(Shift).get(match.matched_shift_id)

        # Find the reciprocal swap request (if any)
        reciprocal_match = None
        if match.reciprocal:
            reciprocal_req = s.query(SwapRequest).filter(
                SwapRequest.requester_id == candidate_shift.nurse_id,
                SwapRequest.desired_date == swap.offered_shift.shift_date,
                SwapRequest.desired_type == swap.offered_shift.shift_type,
                SwapRequest.status == SwapStatus.PENDING
            ).first()
            if reciprocal_req:
                reciprocal_match = s.query(Match).filter(
                    Match.swap_request_id == reciprocal_req.id,
                    Match.matched_shift_id == swap.offered_shift.id
                ).first()

        # Confirm this direction
        match.status = MatchStatus.CONFIRMED
        match.confirmed_at = datetime.utcnow()
        swap.status = SwapStatus.CONFIRMED
        s.commit()

        # Notify requester
        requester = s.query(Nurse).get(swap.requester_id)
        partner   = s.query(Nurse).get(candidate_shift.nurse_id)
        notifier.notify_confirmed(
            requester_email=requester.email,
            requester_name=requester.name,
            partner_name=partner.name,
            date=candidate_shift.shift_date.isoformat(),
            shift_type=candidate_shift.shift_type.value,
        )

        # If reciprocal match was found, confirm it too (automatic mutual sign-off)
        if reciprocal_match:
            reciprocal_match.status = MatchStatus.CONFIRMED
            reciprocal_match.confirmed_at = datetime.utcnow()
            reciprocal_swap = s.query(SwapRequest).get(reciprocal_match.swap_request_id)
            reciprocal_swap.status = SwapStatus.CONFIRMED
            s.commit()
            partner_req = s.query(Nurse).get(reciprocal_swap.requester_id)
            rev_partner = s.query(Nurse).get(swap.requester_id)
            notifier.notify_confirmed(
                requester_email=partner_req.email,
                requester_name=partner_req.name,
                partner_name=rev_partner.name,
                date=swap.offered_shift.shift_date.isoformat(),
                shift_type=swap.offered_shift.shift_type.value,
            )

        return jsonify({
            "match_id": match.id,
            "status": "confirmed",
            "reciprocal_confirmed": reciprocal_match is not None,
        })

    except Exception as exc:
        s.rollback()
        return error(str(exc), 500)
    finally:
        s.close()


# ── POST /nurses ─────────────────────────────────────────────────────────────

@app.route("/nurses", methods=["POST"])
@require_json
def create_nurse():
    body = request.json
    required = ["name", "email", "seniority_years"]
    missing = [k for k in required if k not in body]
    if missing:
        return error(f"Missing fields: {missing}")

    s = Session()
    try:
        nurse = Nurse(
            name=body["name"],
            email=body["email"],
            seniority_years=body["seniority_years"],
            unit=body.get("unit", "ER"),
        )
        s.add(nurse)
        s.commit()
        return jsonify(serialise_nurse(nurse)), 201
    except IntegrityError:
        s.rollback()
        return error(f"Nurse with email {body['email']} already exists")
    except Exception as exc:
        s.rollback()
        return error(str(exc), 500)
    finally:
        s.close()


# ── POST /shifts ─────────────────────────────────────────────────────────────

@app.route("/shifts", methods=["POST"])
@require_json
def create_shift():
    body = request.json
    required = ["nurse_id", "shift_date", "shift_type", "start_time", "end_time"]
    missing = [k for k in required if k not in body]
    if missing:
        return error(f"Missing fields: {missing}")

    try:
        shift_type = ShiftType(body["shift_type"])
    except ValueError:
        return error("shift_type must be 'day' or 'night'")

    s = Session()
    try:
        nurse = s.query(Nurse).get(body["nurse_id"])
        if not nurse:
            return error(f"Nurse id={body['nurse_id']} not found", 404)

        shift = Shift(
            nurse_id=body["nurse_id"],
            shift_date=date.fromisoformat(body["shift_date"]),
            shift_type=shift_type,
            start_time=datetime.fromisoformat(body["start_time"]),
            end_time=datetime.fromisoformat(body["end_time"]),
        )
        s.add(shift)
        s.commit()
        return jsonify(serialise_shift(shift)), 201
    except IntegrityError:
        s.rollback()
        return error("Shift already exists for this nurse on this date")
    except Exception as exc:
        s.rollback()
        return error(str(exc), 500)
    finally:
        s.close()


# ─── Init on startup ──────────────────────────────────────────────────────────

init_db()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5001))
    app.run(host="0.0.0.0", port=port, debug=True)