"""Independent real-money order storefront; never mixes with NS Coins."""
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class StoreProduct(Base):
    __tablename__ = "store_products"
    __table_args__ = (
        UniqueConstraint("guild_id", "sku", name="uq_store_product_sku"),
        CheckConstraint("price_minor > 0 AND (stock IS NULL OR stock >= 0)",
                        name="ck_store_product_price_stock"),
        Index("ix_store_products_public", "guild_id", "active", "sort_order"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    guild_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sku: Mapped[str] = mapped_column(String(40), nullable=False)
    title: Mapped[str] = mapped_column(String(90), nullable=False)
    description: Mapped[str] = mapped_column(String(600), nullable=False, default="")
    category: Mapped[str] = mapped_column(String(40), nullable=False, default="digital")
    subcategory: Mapped[str] = mapped_column(String(60), default="", server_default="", nullable=False)
    variant: Mapped[str] = mapped_column(String(60), default="", server_default="", nullable=False)
    image_url: Mapped[str] = mapped_column(String(500), default="", server_default="", nullable=False)
    fulfillment_hours: Mapped[int | None] = mapped_column(Integer)
    price_minor: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="RUB")
    stock: Mapped[int | None] = mapped_column(Integer)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[int] = mapped_column(BigInteger, nullable=False)
    updated_at: Mapped[int] = mapped_column(BigInteger, nullable=False)


class StoreOrder(Base):
    __tablename__ = "store_orders"
    __table_args__ = (
        UniqueConstraint("guild_id", "interaction_id", name="uq_store_checkout_interaction"),
        CheckConstraint("status IN ('awaiting_payment','payment_reported','processing','completed','cancelled')",
                        name="ck_store_order_status"),
        CheckConstraint("quantity BETWEEN 1 AND 10 AND price_minor > 0",
                        name="ck_store_order_quantity"),
        Index("ix_store_orders_expiry", "guild_id", "status", "expires_at"),
        Index("ix_store_orders_owner", "guild_id", "user_id", "created_at"),
        Index("ix_store_orders_queue", "guild_id", "status", "created_at"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    guild_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    product_id: Mapped[int] = mapped_column(Integer, ForeignKey("store_products.id"), nullable=False)
    interaction_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sku: Mapped[str] = mapped_column(String(40), nullable=False)
    product_title: Mapped[str] = mapped_column(String(90), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    price_minor: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="awaiting_payment")
    expires_at: Mapped[int | None] = mapped_column(BigInteger)
    expiry_notified: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0", nullable=False)
    priority: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    assignee_id: Mapped[int | None] = mapped_column(BigInteger)
    seller_note: Mapped[str] = mapped_column(String(1000), default="", server_default="", nullable=False)
    contact_channel_id: Mapped[int | None] = mapped_column(BigInteger)
    resolution: Mapped[str] = mapped_column(String(20), default="", server_default="", nullable=False)
    dispute_status: Mapped[str] = mapped_column(String(20), default="", server_default="", nullable=False)
    subtotal_minor: Mapped[int | None] = mapped_column(Integer)
    discount_minor: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    promo_code: Mapped[str] = mapped_column(String(32), default="", server_default="", nullable=False)
    refunded_minor: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    paid_at: Mapped[int | None] = mapped_column(BigInteger)
    fulfillment_hours: Mapped[int | None] = mapped_column(Integer)
    staff_message_id: Mapped[int | None] = mapped_column(BigInteger)
    staff_channel_id: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[int] = mapped_column(BigInteger, nullable=False)
    updated_at: Mapped[int] = mapped_column(BigInteger, nullable=False)
    completed_at: Mapped[int | None] = mapped_column(BigInteger)


class StoreOrderEvent(Base):
    __tablename__ = "store_order_events"
    __table_args__ = (Index("ix_store_order_events_order", "order_id", "created_at"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    order_id: Mapped[int] = mapped_column(Integer, ForeignKey("store_orders.id", ondelete="CASCADE"),
                                          nullable=False)
    actor_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    old_status: Mapped[str] = mapped_column(String(20), nullable=False)
    new_status: Mapped[str] = mapped_column(String(20), nullable=False)
    created_at: Mapped[int] = mapped_column(BigInteger, nullable=False)


class StorePanel(Base):
    __tablename__ = "store_panels"
    __table_args__ = (UniqueConstraint("guild_id", "channel_id", "message_id",
                                        name="uq_store_panel_location"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    guild_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    channel_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    message_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    created_by: Mapped[int] = mapped_column(BigInteger, nullable=False)
    created_at: Mapped[int] = mapped_column(BigInteger, nullable=False)


class StorePromo(Base):
    __tablename__ = "store_promos"
    __table_args__ = (
        UniqueConstraint("guild_id", "code", name="uq_store_promo_code"),
        CheckConstraint("percent BETWEEN 1 AND 99 AND uses >= 0 AND (max_uses IS NULL OR max_uses > 0)",
                        name="ck_store_promo_bounds"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    guild_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    code: Mapped[str] = mapped_column(String(32), nullable=False)
    percent: Mapped[int] = mapped_column(Integer, nullable=False)
    max_uses: Mapped[int | None] = mapped_column(Integer)
    uses: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    expires_at: Mapped[int | None] = mapped_column(BigInteger)


class StoreStockMovement(Base):
    __tablename__ = "store_stock_movements"
    __table_args__ = (Index("ix_store_stock_movements_guild", "guild_id", "id"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    guild_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    product_id: Mapped[int] = mapped_column(ForeignKey("store_products.id"), nullable=False)
    order_id: Mapped[int | None] = mapped_column(ForeignKey("store_orders.id"))
    actor_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    before_stock: Mapped[int | None] = mapped_column(Integer)
    after_stock: Mapped[int | None] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(String(20), nullable=False)
    created_at: Mapped[int] = mapped_column(BigInteger, nullable=False)


class StoreOrderAudit(Base):
    __tablename__ = "store_order_audit"
    __table_args__ = (Index("ix_store_order_audit_order", "order_id", "id"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("store_orders.id"), nullable=False)
    actor_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    action: Mapped[str] = mapped_column(String(24), nullable=False)
    detail: Mapped[str] = mapped_column(String(2000), nullable=False)
    created_at: Mapped[int] = mapped_column(BigInteger, nullable=False)
