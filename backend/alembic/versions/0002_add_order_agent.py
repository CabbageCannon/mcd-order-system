"""add seller-side order agent fields

Revision ID: 0002_order_agent
Revises: 0001_initial
"""

from alembic import op
import sqlalchemy as sa


revision = "0002_order_agent"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())

    def add_if_missing(table: str, column: sa.Column) -> None:
        existing = {item["name"] for item in inspector.get_columns(table)}
        if column.name not in existing:
            op.add_column(table, column)

    def index_if_missing(name: str, columns: list[str], unique: bool = False) -> None:
        existing = {item["name"] for item in inspector.get_indexes("business_orders")}
        if name not in existing:
            op.create_index(name, "business_orders", columns, unique=unique)

    add_if_missing("product_variants", sa.Column("match_hints", sa.JSON(), nullable=True))
    for column in [
        sa.Column("raw_customer_request", sa.Text(), nullable=True), sa.Column("parsed_customer_request", sa.JSON(), nullable=True),
        sa.Column("resolved_store", sa.JSON(), nullable=True), sa.Column("resolved_items", sa.JSON(), nullable=True),
        sa.Column("price_quote", sa.JSON(), nullable=True), sa.Column("xianyu_sale_price", sa.Integer(), nullable=True),
        sa.Column("mcd_calculated_price", sa.Integer(), nullable=True), sa.Column("expected_profit", sa.Integer(), nullable=True),
        sa.Column("mcd_order_id", sa.String(length=128), nullable=True), sa.Column("mcd_pay_id", sa.String(length=128), nullable=True),
        sa.Column("mcd_pay_url", sa.Text(), nullable=True), sa.Column("provider_order_status", sa.String(length=128), nullable=True),
        sa.Column("agent_status", sa.String(length=64), nullable=True), sa.Column("agent_trace", sa.JSON(), nullable=True),
        sa.Column("create_order_requested_at", sa.DateTime(timezone=True), nullable=True), sa.Column("creation_attempt_id", sa.String(length=128), nullable=True),
    ]:
        add_if_missing("business_orders", column)
    index_if_missing("ix_business_orders_mcd_order_id", ["mcd_order_id"])
    index_if_missing("ix_business_orders_agent_status", ["agent_status"])
    index_if_missing("uq_business_orders_creation_attempt_id", ["creation_attempt_id"], unique=True)
    op.execute("UPDATE product_variants SET match_hints = '[]' WHERE match_hints IS NULL")
    op.execute("UPDATE business_orders SET raw_customer_request = '' WHERE raw_customer_request IS NULL")
    op.execute("UPDATE business_orders SET agent_status = 'LEGACY' WHERE agent_status IS NULL")
    op.execute("UPDATE business_orders SET agent_trace = '[]' WHERE agent_trace IS NULL")


def downgrade() -> None:
    op.drop_index("uq_business_orders_creation_attempt_id", table_name="business_orders")
    op.drop_index("ix_business_orders_agent_status", table_name="business_orders")
    op.drop_index("ix_business_orders_mcd_order_id", table_name="business_orders")
    for column in [
        "creation_attempt_id", "create_order_requested_at", "agent_trace", "agent_status", "provider_order_status",
        "mcd_pay_url", "mcd_pay_id", "mcd_order_id", "expected_profit", "mcd_calculated_price",
        "xianyu_sale_price", "price_quote", "resolved_items", "resolved_store", "parsed_customer_request",
        "raw_customer_request",
    ]:
        op.drop_column("business_orders", column)
    op.drop_column("product_variants", "match_hints")
