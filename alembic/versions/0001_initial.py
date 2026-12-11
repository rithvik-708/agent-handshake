"""Initial schema: agents (with pgvector columns), negotiations, messages, approvals,
meetings, events, outreach_log, llm_calls.

Revision ID: 0001
Revises:
Create Date: 2026-12-11
"""

import sqlalchemy as sa
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    op.create_table(
        "agents",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("owner_name", sa.String(200), nullable=False),
        sa.Column("headline", sa.Text, nullable=False),
        sa.Column("stage", sa.String(20), nullable=False),
        sa.Column("timezone", sa.String(64), nullable=False),
        sa.Column("skills", JSONB, nullable=False),
        sa.Column("offers", JSONB, nullable=False),
        sa.Column("asks", JSONB, nullable=False),
        sa.Column("availability", JSONB, nullable=False),
        sa.Column("verified_signals", JSONB, nullable=False),
        sa.Column("contact_email", sa.String(320)),
        sa.Column("field_visibility", JSONB, nullable=False),
        sa.Column("preferences", JSONB, nullable=False),
        sa.Column("persona", JSONB),
        sa.Column("offers_vec", Vector(384)),
        sa.Column("asks_vec", Vector(384)),
    )

    op.create_table(
        "negotiations",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("agent_a", sa.String(36), sa.ForeignKey("agents.id"), nullable=False),
        sa.Column("agent_b", sa.String(36), sa.ForeignKey("agents.id"), nullable=False),
        sa.Column("state", sa.String(32), nullable=False),
        sa.Column("turn_count", sa.Integer, nullable=False),
        sa.Column("started_at", sa.DateTime, nullable=False),
        sa.Column("ended_at", sa.DateTime),
        sa.Column("outcome", sa.String(32)),
        sa.Column("tokens_used", sa.Integer, nullable=False),
        sa.Column("agreed_slot", sa.String(64)),
        sa.Column("released", JSONB),
    )

    op.create_table(
        "messages",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("negotiation_id", sa.String(36), sa.ForeignKey("negotiations.id"), nullable=False),
        sa.Column("turn", sa.Integer, nullable=False),
        sa.Column("sender", sa.String(36), nullable=False),
        sa.Column("type", sa.String(32), nullable=False),
        sa.Column("payload", JSONB, nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("flagged", sa.Boolean, nullable=False),
        sa.Column("flag_reason", sa.Text),
    )
    op.create_index("ix_messages_negotiation_id", "messages", ["negotiation_id"])

    op.create_table(
        "approvals",
        sa.Column("negotiation_id", sa.String(36), sa.ForeignKey("negotiations.id"), primary_key=True),
        sa.Column("agent_id", sa.String(36), primary_key=True),
        sa.Column("decision", sa.String(16), nullable=False),
        sa.Column("decided_at", sa.DateTime),
    )

    op.create_table(
        "meetings",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "negotiation_id", sa.String(36), sa.ForeignKey("negotiations.id"), unique=True, nullable=False
        ),
        sa.Column("start", sa.String(32), nullable=False),
        sa.Column("end", sa.String(32), nullable=False),
        sa.Column("ics_path", sa.Text, nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
    )

    op.create_table(
        "events",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("payload", JSONB, nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
    )
    op.create_index("ix_events_kind", "events", ["kind"])

    op.create_table(
        "outreach_log",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("agent_id", sa.String(36), nullable=False),
        sa.Column("target_id", sa.String(36), nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
    )
    op.create_index("ix_outreach_log_agent_id", "outreach_log", ["agent_id"])

    op.create_table(
        "llm_calls",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("purpose", sa.String(32), nullable=False),
        sa.Column("model", sa.String(64), nullable=False),
        sa.Column("input_tokens", sa.Integer, nullable=False),
        sa.Column("output_tokens", sa.Integer, nullable=False),
        sa.Column("negotiation_id", sa.String(36)),
        sa.Column("pair", sa.String(80)),
        sa.Column("latency_ms", sa.Float, nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
    )


def downgrade() -> None:
    for table in (
        "llm_calls",
        "outreach_log",
        "events",
        "meetings",
        "approvals",
        "messages",
        "negotiations",
        "agents",
    ):
        op.drop_table(table)
