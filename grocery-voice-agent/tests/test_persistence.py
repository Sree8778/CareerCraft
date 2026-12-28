"""SQLAlchemy models run against SQLite here; production runs on Postgres.
Types are chosen to be portable (JSON -> JSONB variant on Postgres)."""

from decimal import Decimal

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.models.db import Base, CartItemRow, CartSessionRow, PreferenceProfileRow, UserRow
from src.models.schemas import Cart, CartItem
from src.services.persistence import persist_cart_snapshot
from src.services.profiles import SqlProfileRepository


@pytest.fixture
async def sessionmaker():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def test_profile_round_trip(sessionmaker):
    async with sessionmaker() as db:
        db.add(
            UserRow(
                id="u1",
                email="jordan@example.com",
                display_name="Jordan",
                zip_code="10001",
                stripe_customer_id="cus_1",
                default_payment_method_id="pm_1",
                preferences=PreferenceProfileRow(
                    dietary_flags=["vegetarian"],
                    allergies=["peanut", "shellfish"],
                    brand_preferences={"yogurt": "Chobani"},
                    prefers_organic=True,
                ),
            )
        )
        await db.commit()

    profile = await SqlProfileRepository(sessionmaker).get("u1")
    assert profile.allergies == ["peanut", "shellfish"]
    assert profile.brand_preferences == {"yogurt": "Chobani"}
    assert profile.prefers_organic is True
    assert profile.default_payment_method_id == "pm_1"


async def test_missing_profile(sessionmaker):
    assert await SqlProfileRepository(sessionmaker).get("ghost") is None


async def test_user_without_preferences_gets_defaults(sessionmaker):
    async with sessionmaker() as db:
        db.add(UserRow(id="u2", email="a@b.co", display_name="A"))
        await db.commit()
    profile = await SqlProfileRepository(sessionmaker).get("u2")
    assert profile.allergies == [] and profile.dietary_flags == []


def _cart(items):
    return Cart(session_id="s1", user_id="u1", merchant="kroger", items={i.sku: i for i in items}, version=3)


def _item(sku, qty, price):
    return CartItem(
        sku=sku, name=sku, brand="B", category="c", quantity=qty, unit="each",
        unit_price=Decimal(price), requested_quantity=qty, requested_unit="each",
    )


async def test_cart_snapshot_upserts(sessionmaker):
    async with sessionmaker() as db:
        db.add(UserRow(id="u1", email="u@x.co", display_name="U"))
        await db.commit()

    await persist_cart_snapshot(sessionmaker, _cart([_item("A", 1, "1.00"), _item("B", 2, "2.50")]))
    await persist_cart_snapshot(sessionmaker, _cart([_item("A", 3, "1.00")]))

    async with sessionmaker() as db:
        row = (await db.execute(select(CartSessionRow))).scalar_one()
        assert row.total == Decimal("3.00")
        assert row.version == 3
        count = (await db.execute(select(func.count()).select_from(CartItemRow))).scalar_one()
        assert count == 1
