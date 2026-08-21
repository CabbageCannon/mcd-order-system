"""add chat conversation runtime tables

Revision ID: 0004_chat_conversations
Revises: 0003_provider_raw
"""

from alembic import op
import sqlalchemy as sa


revision = "0004_chat_conversations"
down_revision = "0003_provider_raw"
branch_labels = None
depends_on = None


def _has_table(name: str) -> bool:
    return name in sa.inspect(op.get_bind()).get_table_names()


def upgrade() -> None:
    if not _has_table("conversation_sessions"):
        op.create_table(
            "conversation_sessions",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("title", sa.String(length=256), nullable=False, server_default="新对话"),
            sa.Column("active_order_id", sa.Integer(), sa.ForeignKey("business_orders.id"), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_conversation_sessions_active_order_id", "conversation_sessions", ["active_order_id"])

    if not _has_table("conversation_messages"):
        op.create_table(
            "conversation_messages",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("conversation_id", sa.Integer(), sa.ForeignKey("conversation_sessions.id"), nullable=False),
            sa.Column("role", sa.String(length=32), nullable=False),
            sa.Column("type", sa.String(length=32), nullable=False, server_default="TEXT"),
            sa.Column("content", sa.Text(), nullable=False, server_default=""),
            sa.Column("metadata", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_conversation_messages_conversation_id", "conversation_messages", ["conversation_id"])

    if not _has_table("agent_runs"):
        op.create_table(
            "agent_runs",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("conversation_id", sa.Integer(), sa.ForeignKey("conversation_sessions.id"), nullable=False),
            sa.Column("business_order_id", sa.Integer(), sa.ForeignKey("business_orders.id"), nullable=True),
            sa.Column("status", sa.String(length=32), nullable=False, server_default="QUEUED"),
            sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("duration_ms", sa.Integer(), nullable=True),
            sa.Column("current_step", sa.String(length=128), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_agent_runs_conversation_id", "agent_runs", ["conversation_id"])
        op.create_index("ix_agent_runs_business_order_id", "agent_runs", ["business_order_id"])
        op.create_index("ix_agent_runs_status", "agent_runs", ["status"])

    if not _has_table("agent_events"):
        op.create_table(
            "agent_events",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("run_id", sa.Integer(), sa.ForeignKey("agent_runs.id"), nullable=False),
            sa.Column("order_id", sa.Integer(), sa.ForeignKey("business_orders.id"), nullable=True),
            sa.Column("event_type", sa.String(length=64), nullable=False),
            sa.Column("message", sa.Text(), nullable=False, server_default=""),
            sa.Column("capability", sa.String(length=64), nullable=True),
            sa.Column("provider_tool", sa.String(length=128), nullable=True),
            sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("duration_ms", sa.Integer(), nullable=True),
            sa.Column("metadata", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_agent_events_run_id", "agent_events", ["run_id"])
        op.create_index("ix_agent_events_order_id", "agent_events", ["order_id"])
        op.create_index("ix_agent_events_event_type", "agent_events", ["event_type"])


def downgrade() -> None:
    for table in ("agent_events", "agent_runs", "conversation_messages", "conversation_sessions"):
        if _has_table(table):
            op.drop_table(table)
