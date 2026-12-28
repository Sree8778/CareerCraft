from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Protocol

import stripe


class PaymentError(Exception):
    pass


@dataclass
class ChargeResult:
    charge_id: str
    status: str
    amount_cents: int


class PaymentGateway(Protocol):
    async def charge(
        self,
        *,
        amount_cents: int,
        currency: str,
        customer_id: str,
        payment_method_id: str,
        idempotency_key: str,
        metadata: dict[str, str],
    ) -> ChargeResult: ...

    async def refund(self, charge_id: str, *, idempotency_key: str) -> None: ...


class StripePaymentGateway:
    """Off-session PaymentIntent against a saved PaymentMethod."""

    def __init__(self, api_key: str) -> None:
        self._client = stripe.StripeClient(api_key)

    async def charge(self, *, amount_cents, currency, customer_id, payment_method_id, idempotency_key, metadata):
        try:
            intent = await self._client.v1.payment_intents.create_async(
                params={
                    "amount": amount_cents,
                    "currency": currency,
                    "customer": customer_id,
                    "payment_method": payment_method_id,
                    "confirm": True,
                    "off_session": True,
                    "metadata": metadata,
                },
                options={"idempotency_key": idempotency_key},
            )
        except stripe.StripeError as exc:
            raise PaymentError(getattr(exc, "user_message", None) or "Payment was declined.") from exc
        if intent.status not in ("succeeded", "processing", "requires_capture"):
            raise PaymentError(f"Payment not completed (status={intent.status}).")
        return ChargeResult(charge_id=intent.id, status=intent.status, amount_cents=intent.amount)

    async def refund(self, charge_id: str, *, idempotency_key: str) -> None:
        await self._client.v1.refunds.create_async(
            params={"payment_intent": charge_id}, options={"idempotency_key": idempotency_key}
        )


class MockPaymentGateway:
    """Records charges; honours idempotency keys like Stripe does."""

    def __init__(self) -> None:
        self.charges: list[dict] = []
        self.refunds: list[str] = []
        self.decline_next = False
        self._by_key: dict[str, ChargeResult] = {}

    async def charge(self, *, amount_cents, currency, customer_id, payment_method_id, idempotency_key, metadata):
        if idempotency_key in self._by_key:
            return self._by_key[idempotency_key]
        if self.decline_next:
            self.decline_next = False
            raise PaymentError("Your card was declined.")
        result = ChargeResult(charge_id=f"pi_{uuid.uuid4().hex[:16]}", status="succeeded", amount_cents=amount_cents)
        self.charges.append(
            dict(amount_cents=amount_cents, currency=currency, customer_id=customer_id,
                 payment_method_id=payment_method_id, metadata=metadata, charge_id=result.charge_id)
        )
        self._by_key[idempotency_key] = result
        return result

    async def refund(self, charge_id: str, *, idempotency_key: str) -> None:
        self.refunds.append(charge_id)


def build_payment_gateway(settings) -> PaymentGateway:
    """Stripe when a key is configured; the mock only outside production."""
    if settings.stripe_api_key:
        return StripePaymentGateway(settings.stripe_api_key)
    if settings.environment == "production":
        raise RuntimeError("STRIPE_API_KEY is required in production")
    return MockPaymentGateway()
