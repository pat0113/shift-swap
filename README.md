# Shift Swap — Nurse Scheduling System

Constraint-satisfaction matching for nurse shift swaps. Enforces Brazilian CLT 11-hour minimum rest, flags recovery warnings at 14 hours, and notifies nurses by email.

---

## Quick start

```bash
# 1. Clone
git clone https://github.com/pat0113/shift-swap.git
cd shift-swap

# 2. Install dependencies
pip install -r requirements.txt

# 3. Set Gmail notification key (or leave empty to run without email)
export MATON_API_KEY="your-maton-api-key"

# 4. Run
python app.py
```

API runs on `http://localhost:5001`.

---

## API Endpoints

| Method | Path | Description |
|--------|------|-------------|
| `POST` | `/nurses` | Create a nurse record |
| `POST` | `/shifts` | Create a shift record |
| `POST` | `/request_swap` | Submit a swap request → runs matcher |
| `GET`  | `/view_matches/<swap_id>` | List ranked matches with recovery scores |
| `POST` | `/confirm_swap` | Confirm a match (auto-confirms reciprocal) |
| `GET`  | `/health` | Liveness check |

### Example payload — `POST /request_swap`

```json
{
  "requester_id": 1,
  "offered_shift_id": 3,
  "desired_date": "2026-06-01",
  "desired_type": "night",
  "blackout_dates": ["2026-06-05", "2026-06-06"]
}
```

### Example response — `GET /view_matches/1`

```json
{
  "swap_id": 1,
  "count": 2,
  "matches": [
    {
      "score": 77,
      "seniority_bonus": 22,
      "reciprocal": true,
      "fitness_score_h": 15.0,
      "fitness_level": "HIGH",
      "shift_date": "2026-06-01",
      "shift_type": "night",
      "owner_name": "Jocelyn Santos"
    }
  ]
}
```

---

## Scoring system

**Hard blocks (pair discarded if violated):**
- CLT 11-hour minimum rest between consecutive shifts
- Blackout date on the matched shift

**Soft scoring (0–100):**
- Seniority bonus (more experienced nurse preferred): up to +30 pts
- Reciprocal swap bonus: +15 pts
- Baseline: 50 pts

**Fitness recovery levels:**
- `HIGH` ≥14 h rest ✅ — full recovery
- `MEDIUM` 11–14 h rest ⚠️ — adequate, warning only
- `LOW` <11 h rest 🚫 — blocked by CLT rule

---

## Database

SQLite (`swap.db`). Tables: `nurses`, `shifts`, `swap_requests`, `matches`.
Schema is auto-created on first run.

---

## Notifications

Email via Gmail / Maton gateway. Non-blocking — a delivery failure logs and continues without crashing the API.

To enable, set `MATON_API_KEY` or write it to `~/.openclaw/maton_key.json`.