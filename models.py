"""
models.py — Nurse Shift Swap database schema
SQLite via SQLAlchemy
"""

from datetime import datetime, date
from enum import Enum
from sqlalchemy import (
    create_engine, Column, Integer, String, Date,
    DateTime, Enum as SQLEnum, ForeignKey, Text, UniqueConstraint
)
from sqlalchemy.orm import declarative_base, relationship, sessionmaker

Base = declarative_base()


class ShiftType(str, Enum):
    DAY = "day"       # 07:00–19:00
    NIGHT = "night"  # 19:00–07:00


class SwapStatus(str, Enum):
    PENDING   = "pending"
    MATCHED   = "matched"
    CONFIRMED = "confirmed"
    REJECTED  = "rejected"


class MatchStatus(str, Enum):
    PENDING   = "pending"
    CONFIRMED = "confirmed"
    REJECTED  = "rejected"


class FitnessLevel(str, Enum):
    HIGH   = "HIGH"    # ≥14 h rest — full recovery
    MEDIUM = "MEDIUM"  # 11–14 h rest — adequate
    LOW    = "LOW"     # <11 h rest — CLT violation (blocked)


# ─── Models ──────────────────────────────────────────────────────────────────

class Nurse(Base):
    __tablename__ = "nurses"

    id             = Column(Integer, primary_key=True, autoincrement=True)
    name           = Column(String(120), nullable=False)
    email          = Column(String(254), unique=True, nullable=False)
    seniority_years = Column(Integer, nullable=False, default=0)
    unit           = Column(String(80), nullable=False, default="ER")
    created_at     = Column(DateTime, default=datetime.utcnow)

    shifts         = relationship("Shift", back_populates="nurse")
    swap_requests  = relationship("SwapRequest", back_populates="requester")


class Shift(Base):
    __tablename__ = "shifts"

    id           = Column(Integer, primary_key=True, autoincrement=True)
    nurse_id     = Column(Integer, ForeignKey("nurses.id"), nullable=False)
    shift_date   = Column(Date, nullable=False)
    shift_type   = Column(SQLEnum(ShiftType), nullable=False)  # day | night
    # Start/end are naive UTC; in production, store tz-aware datetimes
    start_time   = Column(DateTime, nullable=False)
    end_time     = Column(DateTime, nullable=False)

    nurse        = relationship("Nurse", back_populates="shifts")
    swap_offers  = relationship("SwapRequest", back_populates="offered_shift")

    __table_args__ = (
        UniqueConstraint("nurse_id", "shift_date", name="uq_nurse_shift_date"),
    )


class SwapRequest(Base):
    __tablename__ = "swap_requests"

    id                = Column(Integer, primary_key=True, autoincrement=True)
    requester_id      = Column(Integer, ForeignKey("nurses.id"), nullable=False)
    offered_shift_id  = Column(Integer, ForeignKey("shifts.id"), nullable=False)
    # What the requester wants instead of their own shift
    desired_date      = Column(Date, nullable=False)
    desired_type      = Column(SQLEnum(ShiftType), nullable=False)
    blackout_dates    = Column(Text, nullable=True)  # JSON list ["YYYY-MM-DD", ...]
    status            = Column(SQLEnum(SwapStatus), default=SwapStatus.PENDING)
    notes             = Column(Text, nullable=True)
    created_at        = Column(DateTime, default=datetime.utcnow)

    requester         = relationship("Nurse", back_populates="swap_requests")
    offered_shift     = relationship("Shift", back_populates="swap_offers")
    matches           = relationship("Match", back_populates="swap_request")


class Match(Base):
    __tablename__ = "matches"

    id                = Column(Integer, primary_key=True, autoincrement=True)
    swap_request_id   = Column(Integer, ForeignKey("swap_requests.id"), nullable=False)
    matched_shift_id  = Column(Integer, ForeignKey("shifts.id"), nullable=False)
    score             = Column(Integer, nullable=False)          # 0–100
    seniority_bonus   = Column(Integer, nullable=False, default=0)
    reciprocal        = Column(Integer, default=0)              # 1 if reciprocal
    fitness_score_h   = Column(Integer, nullable=False)          # rest hours
    fitness_level     = Column(SQLEnum(FitnessLevel))
    status            = Column(SQLEnum(MatchStatus), default=MatchStatus.PENDING)
    confirmed_at      = Column(DateTime, nullable=True)
    created_at        = Column(DateTime, default=datetime.utcnow)

    swap_request      = relationship("SwapRequest", back_populates="matches")


# ─── DB helpers ────────────────────────────────────────────────────────────────

DB_PATH = "swap.db"

engine  = create_engine(f"sqlite:///{DB_PATH}", echo=False)
Session = sessionmaker(bind=engine)


def init_db():
    """Create all tables. Safe to call on an existing DB (no-op for tables)."""
    Base.metadata.create_all(engine)