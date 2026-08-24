"""add conversation draft json

Revision ID: 0005_conversation_draft
Revises: 0004_chat_conversations
"""

from alembic import op
import sqlalchemy as sa


revision = "0005_conversation_draft"
down_revision = "0004_chat_conversations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("conversation_sessions")}
    if "draft_json" not in columns:
        op.add_column("conversation_sessions", sa.Column("draft_json", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("conversation_sessions", "draft_json")
