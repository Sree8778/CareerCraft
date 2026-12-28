import hashlib
import hmac
import json
import time

import jwt
import pytest
from httpx import ASGITransport, AsyncClient

from src.api.main import create_app
from src.core.config import Settings
from src.services.biometric import HmacDeviceAssertionVerifier
from src.services.profiles import InMemoryProfileRepository

SETTINGS = Settings(
    jwt_secret="test-jwt-secret-that-is-long-enough-32b",
    livekit_url="wss://livekit.test",
    livekit_api_key="lk_key",
    livekit_api_secret="lk_secret_that_is_long_enough_for_hs256",
    stripe_webhook_secret="whsec_test",
    device_assertion_secret="device-secret",
)


def bearer(user_id: str) -> dict[str, str]:
    token = jwt.encode(
        {"sub": user_id, "aud": SETTINGS.jwt_audience, "exp": int(time.time()) + 600},
        SETTINGS.jwt_secret,
        algorithm="HS256",
    )
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
async def client(redis_client, merchant, payments, profile):
    profiles = InMemoryProfileRepository([profile, profile.model_copy(update={"user_id": "mallory"})])
    app = create_app(
        SETTINGS,
        redis=redis_client,
        merchants={"kroger": merchant},
        payments=payments,
        profiles=profiles,
        biometric_verifier=HmacDeviceAssertionVerifier(SETTINGS.device_assertion_secret),
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        c.app = app
        yield c


async def _start_session(client, user="user-123") -> str:
    r = await client.post("/api/v1/voice/token", json={"merchant": "kroger"}, headers=bearer(user))
    assert r.status_code == 200, r.text
    return r.json()["session_id"]


async def _add(client, session_id, sku="BREAD-LABREA-SOURDOUGH"):
    cart_service = client.app.state.container.cart_service("kroger")
    await cart_service.add_item(session_id, sku=sku, quantity=1, unit="loaf")


def assertion(user_id: str, session_id: str, amount_cents: int) -> str:
    msg = f"{user_id}:{session_id}:{amount_cents}".encode()
    return hmac.new(SETTINGS.device_assertion_secret.encode(), msg, hashlib.sha256).hexdigest()


class TestVoiceToken:
    async def test_requires_auth(self, client):
        r = await client.post("/api/v1/voice/token", json={})
        assert r.status_code == 401

    async def test_rejects_forged_jwt(self, client):
        bad = jwt.encode({"sub": "user-123", "aud": SETTINGS.jwt_audience}, "wrong-secret-wrong-secret-wrong-secret", algorithm="HS256")
        r = await client.post("/api/v1/voice/token", json={}, headers={"Authorization": f"Bearer {bad}"})
        assert r.status_code == 401

    async def test_issues_scoped_livekit_token(self, client):
        r = await client.post("/api/v1/voice/token", json={"merchant": "kroger"}, headers=bearer("user-123"))
        assert r.status_code == 200
        body = r.json()
        assert body["url"] == "wss://livekit.test"
        claims = jwt.decode(body["token"], SETTINGS.livekit_api_secret, algorithms=["HS256"], options={"verify_aud": False})
        assert claims["sub"] == "user-123"
        assert claims["video"]["room"] == body["room"]
        assert claims["video"]["roomJoin"] is True
        assert claims["video"]["canPublishData"] is True
        assert not claims["video"].get("roomAdmin")
        meta = json.loads(claims["roomConfig"]["metadata"])
        assert meta == {"user_id": "user-123", "session_id": body["session_id"], "merchant": "kroger"}
        assert claims["roomConfig"]["agents"][0]["agentName"] == SETTINGS.agent_name

    async def test_cannot_join_someone_elses_session(self, client):
        sid = await _start_session(client, "user-123")
        r = await client.post("/api/v1/voice/token", json={"session_id": sid}, headers=bearer("mallory"))
        assert r.status_code == 404

    async def test_unknown_merchant(self, client):
        r = await client.post("/api/v1/voice/token", json={"merchant": "safeway"}, headers=bearer("user-123"))
        assert r.status_code == 422


class TestCartEndpoint:
    async def test_returns_live_cart(self, client):
        sid = await _start_session(client)
        await _add(client, sid)
        r = await client.get(f"/api/v1/cart/{sid}", headers=bearer("user-123"))
        assert r.status_code == 200
        body = r.json()
        assert body["cart_total"] == pytest.approx(5.49)
        assert body["items"][0]["sku"] == "BREAD-LABREA-SOURDOUGH"
        assert body["status"] == "active"

    async def test_other_users_cart_is_not_found(self, client):
        sid = await _start_session(client)
        r = await client.get(f"/api/v1/cart/{sid}", headers=bearer("mallory"))
        assert r.status_code == 404

    async def test_missing_cart(self, client):
        r = await client.get("/api/v1/cart/does-not-exist", headers=bearer("user-123"))
        assert r.status_code == 404


class TestCheckoutConfirm:
    async def test_one_tap_checkout(self, client, payments):
        sid = await _start_session(client)
        await _add(client, sid)
        r = await client.post(
            "/api/v1/checkout/confirm",
            json={"session_id": sid, "expected_total": "5.49", "device_assertion": assertion("user-123", sid, 549)},
            headers=bearer("user-123"),
        )
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "completed"
        assert payments.charges[0]["amount_cents"] == 549

    async def test_bad_biometric_assertion(self, client, payments):
        sid = await _start_session(client)
        await _add(client, sid)
        r = await client.post(
            "/api/v1/checkout/confirm",
            json={"session_id": sid, "expected_total": "5.49", "device_assertion": "deadbeef"},
            headers=bearer("user-123"),
        )
        assert r.status_code == 401
        assert payments.charges == []

    async def test_assertion_is_bound_to_the_amount(self, client, payments):
        sid = await _start_session(client)
        await _add(client, sid)
        r = await client.post(
            "/api/v1/checkout/confirm",
            # signed for $1.00 but cart is $5.49
            json={"session_id": sid, "expected_total": "1.00", "device_assertion": assertion("user-123", sid, 100)},
            headers=bearer("user-123"),
        )
        assert r.status_code == 409
        assert payments.charges == []

    async def test_other_user_cannot_checkout(self, client, payments):
        sid = await _start_session(client)
        await _add(client, sid)
        r = await client.post(
            "/api/v1/checkout/confirm",
            json={"session_id": sid, "expected_total": "5.49", "device_assertion": assertion("mallory", sid, 549)},
            headers=bearer("mallory"),
        )
        assert r.status_code == 404
        assert payments.charges == []


class TestStripeWebhook:
    def _sign(self, payload: bytes, secret: str = "whsec_test") -> str:
        ts = int(time.time())
        sig = hmac.new(secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
        return f"t={ts},v1={sig}"

    async def test_valid_signature(self, client):
        payload = json.dumps(
            {"id": "evt_1", "object": "event", "type": "payment_intent.succeeded", "data": {"object": {"id": "pi_1", "object": "payment_intent", "metadata": {}}}}
        ).encode()
        r = await client.post("/api/v1/webhooks/stripe", content=payload, headers={"Stripe-Signature": self._sign(payload)})
        assert r.status_code == 200
        assert r.json() == {"received": True, "type": "payment_intent.succeeded"}

    async def test_invalid_signature(self, client):
        payload = b'{"id": "evt_1", "type": "payment_intent.succeeded"}'
        r = await client.post("/api/v1/webhooks/stripe", content=payload, headers={"Stripe-Signature": self._sign(payload, "whsec_wrong")})
        assert r.status_code == 400


async def test_healthz(client):
    r = await client.get("/healthz")
    assert r.status_code == 200
