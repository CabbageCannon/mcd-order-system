"""store raw provider query payload for agent orders

Revision ID: 0003_provider_raw
Revises: 0002_order_agent
"""

from alembic import op
import sqlalchemy as sa


revision = "0003_provider_raw"
down_revision = "0002_order_agent"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("business_orders")}
    if "provider_raw_status" not in columns:
        op.add_column("business_orders", sa.Column("provider_raw_status", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("business_orders", "provider_raw_status")
