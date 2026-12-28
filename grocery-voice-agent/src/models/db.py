"""PostgreSQL schema (SQLAlchemy 2.0). JSON columns become JSONB on Postgres
and plain JSON elsewhere so the suite can run on SQLite."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, Numeric, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

JSONType = JSON().with_variant(JSONB(), "postgresql")


class Base(DeclarativeBase):
    pass


class UserRow(Base):
    __tablename__ = "user_profiles"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    email: Mapped[str] = mapped_column(String(320), unique=True)
    display_name: Mapped[str] = mapped_column(String(120), default="")
    zip_code: Mapped[str | None] = mapped_column(String(10))
    # Stripe references only (cus_..., pm_...). Never raw card data.
    stripe_customer_id: Mapped[str | None] = mapped_column(String(64))
    default_payment_method_id: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    preferences: Mapped[PreferenceProfileRow | None] = relationship(
        back_populates="user", uselist=False, cascade="all, delete-orphan", lazy="selectin"
    )
    carts: Mapped[list[CartSessionRow]] = relationship(back_populates="user")


class PreferenceProfileRow(Base):
    __tablename__ = "preference_profiles"

    user_id: Mapped[str] = mapped_column(ForeignKey("user_profiles.id", ondelete="CASCADE"), primary_key=True)
    dietary_flags: Mapped[list[str]] = mapped_column(JSONType, default=list)
    allergies: Mapped[list[str]] = mapped_column(JSONType, default=list)
    brand_preferences: Mapped[dict[str, str]] = mapped_column(JSONType, default=dict)
    prefers_organic: Mapped[bool] = mapped_column(Boolean, default=False)
    prefers_store_brand: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    user: Mapped[UserRow] = relationship(back_populates="preferences")


class CartSessionRow(Base):
    __tablename__ = "cart_sessions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("user_profiles.id"), index=True)
    merchant: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(16), default="active")
    version: Mapped[int] = mapped_column(Integer, default=0)
    total: Mapped[Decimal] = mapped_column(Numeric(10, 2), default=Decimal("0"))
    order_id: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    user: Mapped[UserRow] = relationship(back_populates="carts")
    items: Mapped[list[CartItemRow]] = relationship(
        back_populates="cart", cascade="all, delete-orphan", lazy="selectin"
    )


class CartItemRow(Base):
    __tablename__ = "cart_items"
    __table_args__ = (UniqueConstraint("cart_session_id", "sku"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    cart_session_id: Mapped[str] = mapped_column(ForeignKey("cart_sessions.id", ondelete="CASCADE"))
    sku: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(200))
    quantity: Mapped[Decimal] = mapped_column(Numeric(10, 3))
    unit: Mapped[str] = mapped_column(String(8))
    unit_price: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    line_total: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    estimated: Mapped[bool] = mapped_column(Boolean, default=False)

    cart: Mapped[CartSessionRow] = relationship(back_populates="items")
