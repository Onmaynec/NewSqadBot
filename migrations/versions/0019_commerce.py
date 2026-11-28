"""Commerce 2.0: additive migration preserving every existing order and reserve."""
import sqlalchemy as sa
from alembic import op

revision = "0019_commerce"
down_revision = "0018_private_store"
branch_labels = None
depends_on = None


def string(name, length):
    return sa.Column(name, sa.String(length), nullable=False, server_default="")


def number(name):
    return sa.Column(name, sa.Integer(), nullable=False, server_default="0")


def upgrade():
    for col in (string("subcategory", 60), string("variant", 60), string("image_url", 500),
                sa.Column("fulfillment_hours", sa.Integer())):
        op.add_column("store_products", col)
    for col in (sa.Column("expires_at", sa.BigInteger()), sa.Column("expiry_notified", sa.Boolean(), nullable=False, server_default=sa.false()), number("priority"),
                sa.Column("assignee_id", sa.BigInteger()), string("seller_note", 1000),
                sa.Column("contact_channel_id", sa.BigInteger()), string("resolution", 20),
                string("dispute_status", 20), sa.Column("subtotal_minor", sa.Integer()),
                number("discount_minor"), string("promo_code", 32), number("refunded_minor"),
                sa.Column("paid_at", sa.BigInteger()), sa.Column("fulfillment_hours", sa.Integer())):
        op.add_column("store_orders", col)
    # Existing order totals were never discounted. Confirmation time is recoverable
    # from the append-only state history, without inventing missing timestamps.
    op.execute(sa.text("""UPDATE store_orders SET subtotal_minor = price_minor,
        paid_at = (SELECT MIN(created_at) FROM store_order_events
                   WHERE order_id = store_orders.id AND new_status = 'processing')"""))
    op.create_index("ix_store_orders_expiry", "store_orders", ["guild_id", "status", "expires_at"])
    op.create_table("store_promos",
        sa.Column("id", sa.Integer(), primary_key=True), sa.Column("guild_id", sa.BigInteger(), nullable=False),
        sa.Column("code", sa.String(32), nullable=False), sa.Column("percent", sa.Integer(), nullable=False),
        sa.Column("max_uses", sa.Integer()), sa.Column("uses", sa.Integer(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False), sa.Column("expires_at", sa.BigInteger()),
        sa.UniqueConstraint("guild_id", "code", name="uq_store_promo_code"),
        sa.CheckConstraint("percent BETWEEN 1 AND 99 AND uses >= 0 AND (max_uses IS NULL OR max_uses > 0)",
                           name="ck_store_promo_bounds"))
    op.create_table("store_stock_movements",
        sa.Column("id", sa.Integer(), primary_key=True), sa.Column("guild_id", sa.BigInteger(), nullable=False),
        sa.Column("product_id", sa.Integer(), sa.ForeignKey("store_products.id"), nullable=False),
        sa.Column("order_id", sa.Integer(), sa.ForeignKey("store_orders.id")),
        sa.Column("actor_id", sa.BigInteger(), nullable=False),
        sa.Column("before_stock", sa.Integer()), sa.Column("after_stock", sa.Integer()),
        sa.Column("reason", sa.String(20), nullable=False), sa.Column("created_at", sa.BigInteger(), nullable=False))
    op.create_index("ix_store_stock_movements_guild", "store_stock_movements", ["guild_id", "id"])
    op.create_table("store_order_audit",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("order_id", sa.Integer(), sa.ForeignKey("store_orders.id"), nullable=False),
        sa.Column("actor_id", sa.BigInteger(), nullable=False), sa.Column("action", sa.String(24), nullable=False),
        sa.Column("detail", sa.String(2000), nullable=False), sa.Column("created_at", sa.BigInteger(), nullable=False))
    op.create_index("ix_store_order_audit_order", "store_order_audit", ["order_id", "id"])


def downgrade():
    # Downgrading would discard refund, coupon and reserve metadata. Restore the
    # pre-upgrade backup instead; never silently lose financial records.
    raise RuntimeError("0019: restore a verified pre-upgrade DB backup to roll back safely")
