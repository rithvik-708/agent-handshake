"""SQLAlchemy tables.

Vectors use pgvector on Postgres and fall back to a JSON list on SQLite, so the test suite
runs offline without Docker. Matching uses the pgvector `<=>` operator when it can.
"""

import uuid
from datetime import UTC, datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import TypeDecorator

EMBED_DIM = 384

JSONType = JSON().with_variant(JSONB(), "postgresql")


def utcnow() -> datetime:
    """Naive UTC timestamp (stored the same way on Postgres and SQLite)."""
    return datetime.now(UTC).replace(tzinfo=None)


def new_id() -> str:
    return str(uuid.uuid4())


class VectorType(TypeDecorator):
    impl = JSON
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            return dialect.type_descriptor(Vector(EMBED_DIM))
        return dialect.type_descriptor(JSON())

    def process_bind_param(self, value, dialect):
        return None if value is None else [float(x) for x in value]

    def process_result_value(self, value, dialect):
        return None if value is None else [float(x) for x in value]


class Base(DeclarativeBase):
    pass


class Agent(Base):
    __tablename__ = "agents"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    owner_name: Mapped[str] = mapped_column(String(200))
    headline: Mapped[str] = mapped_column(Text)
    stage: Mapped[str] = mapped_column(String(20))
    timezone: Mapped[str] = mapped_column(String(64))
    skills: Mapped[list] = mapped_column(JSONType, default=list)
    offers: Mapped[list] = mapped_column(JSONType, default=list)
    asks: Mapped[list] = mapped_column(JSONType, default=list)
    availability: Mapped[list] = mapped_column(JSONType, default=list)
    verified_signals: Mapped[list] = mapped_column(JSONType, default=list)
    contact_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    field_visibility: Mapped[dict] = mapped_column(JSONType, default=dict)
    preferences: Mapped[dict] = mapped_column(JSONType, default=dict)
    # Scripted behaviour for simulated external agents (e.g. the malicious "Mallory").
    # Never shown through the API or to any LLM.
    persona: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    offers_vec: Mapped[list | None] = mapped_column(VectorType(), nullable=True)
    asks_vec: Mapped[list | None] = mapped_column(VectorType(), nullable=True)


class Negotiation(Base):
    __tablename__ = "negotiations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    agent_a: Mapped[str] = mapped_column(ForeignKey("agents.id"))
    agent_b: Mapped[str] = mapped_column(ForeignKey("agents.id"))
    # running | awaiting_approval | booked | rejected | ended
    state: Mapped[str] = mapped_column(String(32), default="running")
    turn_count: Mapped[int] = mapped_column(Integer, default=0)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # accept | decline | turn_limit | protocol_error | safety_block
    outcome: Mapped[str | None] = mapped_column(String(32), nullable=True)
    tokens_used: Mapped[int] = mapped_column(Integer, default=0)
    agreed_slot: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # mutual_opt_in fields released to each side after both approvals: {agent_id: {...}}
    released: Mapped[dict | None] = mapped_column(JSONType, nullable=True)


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    negotiation_id: Mapped[str] = mapped_column(ForeignKey("negotiations.id"), index=True)
    turn: Mapped[int] = mapped_column(Integer)
    sender: Mapped[str] = mapped_column(String(36))
    type: Mapped[str] = mapped_column(String(32))
    payload: Mapped[dict] = mapped_column(JSONType)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    flagged: Mapped[bool] = mapped_column(Boolean, default=False)
    flag_reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class Approval(Base):
    __tablename__ = "approvals"

    negotiation_id: Mapped[str] = mapped_column(ForeignKey("negotiations.id"), primary_key=True)
    agent_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    decision: Mapped[str] = mapped_column(String(16), default="pending")
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class Meeting(Base):
    __tablename__ = "meetings"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    negotiation_id: Mapped[str] = mapped_column(ForeignKey("negotiations.id"), unique=True)
    start: Mapped[str] = mapped_column(String(32))
    end: Mapped[str] = mapped_column(String(32))
    ics_path: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Event(Base):
    __tablename__ = "events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(32), index=True)
    payload: Mapped[dict] = mapped_column(JSONType)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class OutreachLog(Base):
    __tablename__ = "outreach_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    agent_id: Mapped[str] = mapped_column(String(36), index=True)
    target_id: Mapped[str] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class LLMCall(Base):
    """One row per LLM call, so token use can be reported per match and per negotiation."""

    __tablename__ = "llm_calls"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    purpose: Mapped[str] = mapped_column(String(32))  # score | negotiate | classify
    model: Mapped[str] = mapped_column(String(64))
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    negotiation_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    pair: Mapped[str | None] = mapped_column(String(80), nullable=True)
    latency_ms: Mapped[float] = mapped_column(Float, default=0.0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
