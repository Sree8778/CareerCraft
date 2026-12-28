"""Checkout orchestration shared by the voice tool and the 1-tap REST path.

Order of operations is chosen so the customer is never charged for a cart
they didn't see:

1. idempotency: an already-placed order is replayed, not re-charged
2. re-price against the merchant -> abort if anything changed
3. stock check -> abort if anything is short
4. pick delivery slot, compute total
5. (unconfirmed -> preview only)
6. lock cart (status=checking_out), charge, create order
7. order failure after charge -> refund and reopen cart
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from src.models.schemas import Cart, DeliverySlot, OrderLine, OrderRequest, UserProfile, to_money
from src.services.cart_service import CartError, CartService, MutationResult
from src.services.merchants.base import BaseMerchantAdapter, MerchantError
from src.services.payments import PaymentError, PaymentGateway


@dataclass
class CheckoutOutcome:
    status: str  # needs_confirmation | completed | price_changed | out_of_stock | in_progress | error
    error: str | None = None
    message: str = ""
    subtotal: Decimal = Decimal("0")
    delivery_fee: Decimal = Decimal("0")
    total: Decimal = Decimal("0")
    delivery_slot: DeliverySlot | None = None
    order_id: str | None = None
    charge_id: str | None = None
    skus: list[str] = field(default_factory=list)
    price_changes: list[MutationResult] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "error": self.error,
            "message": self.message,
            "subtotal": float(self.subtotal),
            "delivery_fee": float(self.delivery_fee),
            "total": float(self.total),
            "delivery_slot": self.delivery_slot.to_wire() if self.delivery_slot else None,
            "order_id": self.order_id,
            "skus": self.skus,
        }


def _error(code: str, message: str, **kw) -> CheckoutOutcome:
    return CheckoutOutcome(status="error", error=code, message=message, **kw)


class CheckoutService:
    def __init__(self, *, cart_service: CartService, merchant: BaseMerchantAdapter, payments: PaymentGateway) -> None:
        self.carts = cart_service
        self.merchant = merchant
        self.payments = payments

    async def checkout(
        self,
        session_id: str,
        profile: UserProfile,
        *,
        confirm: bool,
        expected_total: Decimal | None = None,
    ) -> CheckoutOutcome:
        cart = await self.carts.get(session_id)
        if cart is None or cart.user_id != profile.user_id:
            return _error("CART_NOT_FOUND", "I can't find your cart.")
        if cart.status == "checked_out":
            return self._replay(cart)
        if cart.status == "checking_out":
            return CheckoutOutcome(status="in_progress", message="Your order is already being placed.")
        if not cart.items:
            return _error("EMPTY_CART", "Your cart is empty.")

        # 2. re-price
        current = await self.merchant.get_items(list(cart.items))
        missing = [sku for sku in cart.items if sku not in current]
        if missing:
            return CheckoutOutcome(status="out_of_stock", skus=missing, message="Some items are no longer sold.")
        try:
            changes = await self.carts.reprice(session_id, {sku: p.price for sku, p in current.items()})
        except CartError:
            # Another confirm (voice vs. 1-tap) locked the cart after our status check.
            latest = await self.carts.get(session_id)
            if latest is not None and latest.status == "checked_out":
                return self._replay(latest)
            return CheckoutOutcome(status="in_progress", message="Your order is already being placed.")
        if changes:
            cart = changes[-1].cart
            subtotal, fee, slot = await self._totals(cart, profile)
            return CheckoutOutcome(
                status="price_changed",
                message="Some prices changed since you added them. Please review the new total.",
                subtotal=subtotal, delivery_fee=fee, total=subtotal + fee, delivery_slot=slot,
                skus=[c.item.sku for c in changes], price_changes=changes,
            )

        # 3. stock
        short = []
        for item in cart.items.values():
            if not (await self.merchant.check_stock(item.sku, item.quantity)).available:
                short.append(item.sku)
        if short:
            return CheckoutOutcome(status="out_of_stock", skus=short, message="Some items are out of stock.")

        # 4. totals + slot
        subtotal, fee, slot = await self._totals(cart, profile)
        if slot is None:
            return _error("NO_DELIVERY_SLOTS", "There are no delivery windows available right now.")
        total = subtotal + fee
        base = dict(subtotal=subtotal, delivery_fee=fee, total=total, delivery_slot=slot)

        if not confirm:
            return CheckoutOutcome(status="needs_confirmation", message="Please confirm your order.", **base)
        if expected_total is not None and to_money(expected_total) != total:
            return _error("TOTAL_MISMATCH", "The cart total changed. Please review before paying.", **base)
        if not (profile.stripe_customer_id and profile.default_payment_method_id):
            return _error("NO_PAYMENT_METHOD", "Please add a payment method in the app first.", **base)

        # 6. lock + charge + order
        if not await self._transition(session_id, "active", "checking_out", expected_version=cart.version):
            return CheckoutOutcome(status="in_progress", message="Your cart changed or is being checked out.")
        idem = f"checkout:{session_id}:v{cart.version}"
        try:
            charge = await self.payments.charge(
                amount_cents=int(total * 100),
                currency="usd",
                customer_id=profile.stripe_customer_id,
                payment_method_id=profile.default_payment_method_id,
                idempotency_key=idem,
                metadata={"session_id": session_id, "user_id": profile.user_id, "merchant": self.merchant.name},
            )
        except PaymentError as exc:
            await self._transition(session_id, "checking_out", "active")
            return _error("PAYMENT_FAILED", str(exc), **base)

        try:
            order = await self.merchant.create_order(
                OrderRequest(
                    session_id=session_id,
                    user_id=profile.user_id,
                    lines=[OrderLine(sku=i.sku, quantity=i.quantity, unit=i.unit) for i in cart.items.values()],
                    delivery_slot_id=slot.slot_id,
                    payment_reference=charge.charge_id,
                    total=total,
                )
            )
        except (MerchantError, ValueError) as exc:
            await self.payments.refund(charge.charge_id, idempotency_key=f"refund:{idem}")
            await self._transition(session_id, "checking_out", "active")
            return _error("ORDER_FAILED", f"The store couldn't place the order ({exc}). You were not charged.", **base)

        outcome = CheckoutOutcome(
            status="completed",
            message="Your order is placed.",
            order_id=order.order_id,
            charge_id=charge.charge_id,
            **{**base, "delivery_slot": order.delivery_slot},
        )
        await self._transition(
            session_id, "checking_out", "checked_out", order_id=order.order_id, result=outcome.to_dict()
        )
        return outcome

    async def _totals(self, cart: Cart, profile: UserProfile) -> tuple[Decimal, Decimal, DeliverySlot | None]:
        slots = await self.merchant.get_delivery_slots(profile.zip_code)
        slot = min(slots, key=lambda s: (s.fee, s.start)) if slots else None
        fee = to_money(slot.fee) if slot else Decimal("0.00")
        return cart.total, fee, slot

    async def _transition(
        self,
        session_id: str,
        from_status: str,
        to_status: str,
        *,
        expected_version: int | None = None,
        order_id: str | None = None,
        result: dict | None = None,
    ) -> bool:
        store = self.carts.store
        async with store.lock(session_id):
            cart = await store.load(session_id)
            if cart is None or cart.status != from_status:
                return False
            if expected_version is not None and cart.version != expected_version:
                return False
            cart.status = to_status  # type: ignore[assignment]
            if order_id:
                cart.order_id = order_id
            if result is not None:
                cart.checkout_result = result
            await store.save(cart)
            return True

    @staticmethod
    def _replay(cart: Cart) -> CheckoutOutcome:
        r = cart.checkout_result or {}
        slot = r.get("delivery_slot")
        return CheckoutOutcome(
            status="completed",
            message="This order was already placed.",
            order_id=cart.order_id,
            subtotal=Decimal(str(r.get("subtotal", cart.total))),
            delivery_fee=Decimal(str(r.get("delivery_fee", 0))),
            total=Decimal(str(r.get("total", cart.total))),
            delivery_slot=DeliverySlot(slot_id=slot["slot_id"], start=slot["start"], end=slot["end"], fee=Decimal(str(slot["fee"]))) if slot else None,
        )
