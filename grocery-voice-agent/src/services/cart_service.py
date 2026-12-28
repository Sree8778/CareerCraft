"""Real-time cart state, cached in Redis.

Redis is the source of truth while a voice session is live (fast reads for
the agent, the data channel and REST). Postgres receives snapshots via
`services.persistence` at checkout / session end.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import AsyncIterator, Literal

from redis.asyncio import Redis

from src.core.units import QuantityResolution, UnitConversionError, UnknownUnitError, resolve_quantity
from src.models.schemas import Cart, CartItem, Product
from src.services.merchants.base import BaseMerchantAdapter

MAX_PACKAGES = 48  # guards against mis-heard quantities ("forty" vs "four hundred")
MAX_POUNDS = 50


class CartError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class MutationResult:
    action: Literal["ADD", "REMOVE", "UPDATE"]
    item: CartItem
    cart: Cart
    product: Product | None = None
    resolution: QuantityResolution | None = None


class CartStore:
    def __init__(self, redis: Redis, ttl_seconds: int = 6 * 3600) -> None:
        self.redis = redis
        self.ttl = ttl_seconds

    @staticmethod
    def _key(session_id: str) -> str:
        return f"cart:{session_id}"

    async def load(self, session_id: str) -> Cart | None:
        raw = await self.redis.get(self._key(session_id))
        return Cart.model_validate_json(raw) if raw else None

    async def save(self, cart: Cart) -> None:
        cart.updated_at = datetime.now(timezone.utc)
        await self.redis.set(self._key(cart.session_id), cart.model_dump_json(), ex=self.ttl)

    @asynccontextmanager
    async def lock(self, session_id: str) -> AsyncIterator[None]:
        # Cross-process lock: the voice worker, the data channel and the REST
        # checkout endpoint can all mutate the same cart.
        async with self.redis.lock(f"lock:{self._key(session_id)}", timeout=10, blocking_timeout=5):
            yield


class CartService:
    def __init__(self, store: CartStore, merchant: BaseMerchantAdapter) -> None:
        self.store = store
        self.merchant = merchant

    async def get(self, session_id: str) -> Cart | None:
        return await self.store.load(session_id)

    async def get_or_create(self, session_id: str, *, user_id: str) -> Cart:
        async with self.store.lock(session_id):
            cart = await self.store.load(session_id)
            if cart is None:
                cart = Cart(session_id=session_id, user_id=user_id, merchant=self.merchant.name)
                await self.store.save(cart)
            elif cart.user_id != user_id:
                raise CartError("CART_NOT_FOUND", "No such cart.")
            return cart

    async def _open_cart(self, session_id: str) -> Cart:
        cart = await self.store.load(session_id)
        if cart is None:
            raise CartError("CART_NOT_FOUND", "No active cart for this session.")
        if cart.status != "active":
            raise CartError("CART_CLOSED", "This order has already been placed.")
        return cart

    async def add_item(self, session_id: str, *, sku: str, quantity: float, unit: str) -> MutationResult:
        product = await self.merchant.get_item(sku)
        if product is None:
            raise CartError("SKU_NOT_FOUND", f"I couldn't find item {sku}.")
        try:
            resolution = resolve_quantity(quantity, unit, product)
        except UnknownUnitError as exc:
            raise CartError("UNKNOWN_UNIT", str(exc)) from exc
        except UnitConversionError as exc:
            code = "INVALID_QUANTITY" if "positive" in str(exc) else "INCOMPATIBLE_UNIT"
            raise CartError(code, str(exc)) from exc

        async with self.store.lock(session_id):
            cart = await self._open_cart(session_id)
            existing = cart.items.get(sku)
            new_qty = resolution.quantity + (existing.quantity if existing else 0)
            self._check_limits(new_qty, resolution.billed_unit)
            item = CartItem(
                sku=sku,
                name=product.name,
                brand=product.brand,
                category=product.category,
                quantity=round(new_qty, 3),
                unit=resolution.billed_unit,
                unit_price=product.price,
                requested_quantity=quantity,
                requested_unit=unit,
                estimated=resolution.estimated or bool(existing and existing.estimated),
                organic=product.organic,
            )
            cart.items[sku] = item
            cart.version += 1
            await self.store.save(cart)
        return MutationResult("UPDATE" if existing else "ADD", item, cart, product, resolution)

    async def set_quantity(self, session_id: str, *, sku: str, quantity: float) -> MutationResult:
        """Set an absolute quantity in the item's billed unit (from the touch UI)."""
        if quantity <= 0:
            return await self.remove_item(session_id, sku=sku)
        async with self.store.lock(session_id):
            cart = await self._open_cart(session_id)
            item = cart.items.get(sku)
            if item is None:
                raise CartError("NOT_IN_CART", "That item isn't in your cart.")
            if item.unit == "each":
                quantity = float(round(quantity))
            self._check_limits(quantity, item.unit)
            item = item.model_copy(update={"quantity": quantity})
            cart.items[sku] = item
            cart.version += 1
            await self.store.save(cart)
        return MutationResult("UPDATE", item, cart)

    async def remove_item(self, session_id: str, *, sku: str) -> MutationResult:
        async with self.store.lock(session_id):
            cart = await self._open_cart(session_id)
            item = cart.items.pop(sku, None)
            if item is None:
                raise CartError("NOT_IN_CART", "That item isn't in your cart.")
            cart.version += 1
            await self.store.save(cart)
        return MutationResult("REMOVE", item, cart)

    async def reprice(self, session_id: str, prices: dict[str, Decimal]) -> list[MutationResult]:
        """Apply current merchant prices; returns one UPDATE per changed line."""
        results: list[MutationResult] = []
        async with self.store.lock(session_id):
            cart = await self._open_cart(session_id)
            for sku, price in prices.items():
                item = cart.items.get(sku)
                if item is None or item.unit_price == price:
                    continue
                item = item.model_copy(update={"unit_price": price})
                cart.items[sku] = item
                cart.version += 1
                results.append(MutationResult("UPDATE", item, cart))
            if results:
                await self.store.save(cart)
        return results

    @staticmethod
    def _check_limits(quantity: float, unit: str) -> None:
        limit = MAX_POUNDS if unit == "lb" else MAX_PACKAGES
        if quantity > limit:
            raise CartError(
                "QUANTITY_TOO_LARGE",
                f"That's more than {limit} {'pounds' if unit == 'lb' else 'items'}. Please confirm on screen.",
            )
