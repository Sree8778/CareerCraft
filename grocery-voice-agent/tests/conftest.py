"""Shared fixtures. Everything here runs fully offline: Redis is faked with
fakeredis, Stripe with an in-memory gateway, merchants with seeded mocks."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import fakeredis
import pytest

from src.agent.tools import GroceryToolkit
from src.models.schemas import UserProfile
from src.services.cart_service import CartService, CartStore
from src.services.checkout_service import CheckoutService
from src.services.merchants.mock import MockKrogerAdapter
from src.services.payments import MockPaymentGateway


class RecordingEmitter:
    """Stands in for the WebRTC data channel; records every payload."""

    def __init__(self) -> None:
        self.payloads: list[dict[str, Any]] = []

    async def emit(self, payload: dict[str, Any]) -> None:
        self.payloads.append(payload)

    def of(self, event: str) -> list[dict[str, Any]]:
        return [p for p in self.payloads if p["event"] == event]


@pytest.fixture
def redis_client():
    return fakeredis.aioredis.FakeRedis(decode_responses=True)


@pytest.fixture
def merchant():
    return MockKrogerAdapter()


@pytest.fixture
def payments():
    return MockPaymentGateway()


@pytest.fixture
def cart_service(redis_client, merchant):
    return CartService(store=CartStore(redis_client), merchant=merchant)


@pytest.fixture
def checkout_service(cart_service, merchant, payments):
    return CheckoutService(cart_service=cart_service, merchant=merchant, payments=payments)


@pytest.fixture
def profile() -> UserProfile:
    return UserProfile(
        user_id="user-123",
        display_name="Jordan",
        zip_code="45202",
        stripe_customer_id="cus_test_123",
        default_payment_method_id="pm_test_visa",
    )


@pytest.fixture
def peanut_profile(profile) -> UserProfile:
    return profile.model_copy(update={"allergies": ["peanuts"]})


@pytest.fixture
def emitter() -> RecordingEmitter:
    return RecordingEmitter()


@pytest.fixture
def make_toolkit(cart_service, merchant, checkout_service, emitter):
    async def _make(user_profile: UserProfile, session_id: str = "sess-1") -> GroceryToolkit:
        await cart_service.get_or_create(session_id, user_id=user_profile.user_id)
        return GroceryToolkit(
            session_id=session_id,
            profile=user_profile,
            cart_service=cart_service,
            merchant=merchant,
            checkout_service=checkout_service,
            emitter=emitter,
        )

    return _make


@pytest.fixture
async def toolkit(make_toolkit, profile):
    return await make_toolkit(profile)


def money(value: float | str) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.01"))
