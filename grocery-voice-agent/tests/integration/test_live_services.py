"""Integration tests against real Postgres (pgvector) and Redis.

    docker compose up -d postgres redis
    uv run pytest tests/integration

Skipped automatically when the services aren't reachable.
"""

from __future__ import annotations

import asyncio
import os
import uuid

import pytest
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.agent.tools import GroceryToolkit
from src.models.db import Base, PreferenceProfileRow, UserRow
from src.services.cart_service import CartService, CartStore
from src.services.checkout_service import CheckoutService
from src.services.merchants.mock import MockInstacartAdapter
from src.services.payments import MockPaymentGateway
from src.services.persistence import persist_cart_snapshot
from src.services.profiles import SqlProfileRepository
from tests.conftest import RecordingEmitter

PG_URL = os.getenv("TEST_DATABASE_URL", "postgresql+asyncpg://grocery:grocery@localhost:5432/grocery")
REDIS_URL = os.getenv("TEST_REDIS_URL", "redis://localhost:6379/15")


@pytest.fixture
async def redis():
    client = Redis.from_url(REDIS_URL, decode_responses=True)
    try:
        await client.ping()
    except Exception:
        pytest.skip("Redis not reachable")
    yield client
    await client.flushdb()
    await client.aclose()


@pytest.fixture
async def pg():
    engine = create_async_engine(PG_URL)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
            await conn.run_sync(Base.metadata.create_all)
    except Exception:
        await engine.dispose()
        pytest.skip("Postgres not reachable")
    yield async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


async def test_pgvector_extension_and_jsonb(pg):
    async with pg() as db:
        ext = (await db.execute(text("SELECT extname FROM pg_extension WHERE extname = 'vector'"))).scalar()
        assert ext == "vector"
        col_type = (
            await db.execute(
                text(
                    "SELECT data_type FROM information_schema.columns "
                    "WHERE table_name = 'preference_profiles' AND column_name = 'allergies'"
                )
            )
        ).scalar()
        assert col_type == "jsonb"


async def test_end_to_end_voice_order(redis, pg):
    """Profile from Postgres -> cart in Redis -> checkout -> snapshot back to Postgres."""
    async with pg() as db:
        db.add(
            UserRow(
                id="u-int", email="int@example.com", display_name="Riley", zip_code="94103",
                stripe_customer_id="cus_int", default_payment_method_id="pm_int",
                preferences=PreferenceProfileRow(allergies=["peanut"], brand_preferences={"yogurt": "Chobani"}),
            )
        )
        await db.commit()

    profile = await SqlProfileRepository(pg).get("u-int")
    merchant = MockInstacartAdapter()
    carts = CartService(store=CartStore(redis), merchant=merchant)
    payments = MockPaymentGateway()
    emitter = RecordingEmitter()
    session_id = uuid.uuid4().hex
    await carts.get_or_create(session_id, user_id="u-int")
    tk = GroceryToolkit(
        session_id=session_id, profile=profile, cart_service=carts, merchant=merchant,
        checkout_service=CheckoutService(cart_service=carts, merchant=merchant, payments=payments),
        emitter=emitter,
    )

    assert (await tk.add_to_cart("PB-JIF-CREAMY-16", 1, "jar"))["status"] == "blocked"
    await tk.add_to_cart("MILK-HORIZON-ORG-WHOLE-HG", 1, "gallon")  # 2 x 4.79
    await tk.add_to_cart("APPLE-HONEYCRISP-LB", 2, "lb")  # 5.98
    result = await tk.checkout_cart(confirm=True)

    assert result["status"] == "completed"
    assert payments.charges[0]["amount_cents"] == 1556
    assert result["order_id"].startswith("IC-")

    cart = await carts.get(session_id)
    await persist_cart_snapshot(pg, cart)
    async with pg() as db:
        row = (await db.execute(text("SELECT status, total FROM cart_sessions WHERE id = :id"), {"id": session_id})).one()
        assert row.status == "checked_out" and float(row.total) == 15.56
    assert await redis.ttl(f"cart:{session_id}") > 0


async def test_concurrent_mutations_do_not_lose_updates(redis):
    """Voice tool + touch screen hitting the same cart at once (real Redis lock)."""
    merchant = MockInstacartAdapter()
    carts = CartService(store=CartStore(redis), merchant=merchant)
    session_id = uuid.uuid4().hex
    await carts.get_or_create(session_id, user_id="u1")

    await asyncio.gather(
        *[carts.add_item(session_id, sku="EGGS-KROGER-LARGE-12", quantity=1, unit="dozen") for _ in range(20)]
    )
    cart = await carts.get(session_id)
    assert cart.items["EGGS-KROGER-LARGE-12"].quantity == 20
    assert cart.version == 20


async def test_concurrent_checkout_charges_once(redis):
    """Voice confirm and REST 1-tap confirm racing: exactly one charge."""
    from src.models.schemas import UserProfile

    merchant = MockInstacartAdapter()
    carts = CartService(store=CartStore(redis), merchant=merchant)
    payments = MockPaymentGateway()
    checkout = CheckoutService(cart_service=carts, merchant=merchant, payments=payments)
    profile = UserProfile(user_id="u1", stripe_customer_id="cus", default_payment_method_id="pm")
    session_id = uuid.uuid4().hex
    await carts.get_or_create(session_id, user_id="u1")
    await carts.add_item(session_id, sku="BREAD-LABREA-SOURDOUGH", quantity=1, unit="loaf")

    outcomes = await asyncio.gather(*[checkout.checkout(session_id, profile, confirm=True) for _ in range(5)])

    assert len(payments.charges) == 1
    assert len(merchant.orders) == 1
    assert sum(o.status == "completed" for o in outcomes) >= 1
