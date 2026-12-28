"""Agent tool implementations, independent of LiveKit.

`voice_worker.GroceryAgent` exposes these as LLM function tools, and
`data_channel.ClientEventRouter` calls the same methods for touch input, so
voice and screen can never disagree about cart rules.

Each tool returns a dict with:
  status  - ok | no_results | blocked | error | <checkout statuses>
  say     - a short, speakable sentence for the LLM to paraphrase
  ...     - structured data (SKUs, totals) the LLM may need for the next call
"""

from __future__ import annotations

import logging
from decimal import Decimal
from typing import Any

from src.agent.data_channel import Emitter
from src.models.schemas import CartMutatedEvent, Product, UserProfile
from src.services.cart_service import CartError, CartService, MutationResult
from src.services.checkout_service import CheckoutService
from src.services.dietary import SafetyAssessment, assess
from src.services.merchants.base import BaseMerchantAdapter

logger = logging.getLogger(__name__)

MAX_SPOKEN_OPTIONS = 3
MAX_SAY_CHARS = 280


def _usd(value: Decimal | float) -> str:
    return f"${float(value):,.2f}"


def _qty(value: float) -> str:
    return f"{value:g}"


class GroceryToolkit:
    def __init__(
        self,
        *,
        session_id: str,
        profile: UserProfile,
        cart_service: CartService,
        merchant: BaseMerchantAdapter,
        checkout_service: CheckoutService,
        emitter: Emitter,
    ) -> None:
        self.session_id = session_id
        self.profile = profile
        self.carts = cart_service
        self.merchant = merchant
        self.checkout_service = checkout_service
        self.emitter = emitter

    # ------------------------------------------------------------------ helpers

    async def _emit_mutation(self, result: MutationResult) -> dict[str, Any]:
        payload = CartMutatedEvent(
            action=result.action,
            item=result.item.to_wire(),
            cart_total=float(result.cart.total),
            session_id=self.session_id,
            cart_version=result.cart.version,
        ).model_dump()
        await self.emitter.emit(payload)
        return payload

    def _product_view(self, product: Product, safety: SafetyAssessment) -> dict[str, Any]:
        return {
            **product.to_wire(),
            "allergen_conflict": safety.allergen_conflict,
            "diet_conflict": safety.diet_conflict,
            "warnings": safety.warnings,
        }

    @staticmethod
    def _err(exc: CartError) -> dict[str, Any]:
        return {"status": "error", "error": exc.code, "say": exc.message}

    def _rank(self, products: list[Product], brand_preference: str | None) -> list[tuple[Product, SafetyAssessment]]:
        explicit = brand_preference.lower() if brand_preference else None

        def key(pair: tuple[int, Product, SafetyAssessment]):
            idx, p, s = pair
            preferred = explicit or (self.profile.brand_preferences.get(p.category) or "").lower() or None
            return (
                s.allergen_conflict,  # safe first, always
                s.diet_conflict,
                not (preferred and preferred in p.brand.lower()),
                not (self.profile.prefers_store_brand and p.store_brand),
                not (self.profile.prefers_organic and p.organic),
                idx,  # otherwise keep merchant relevance order
            )

        triples = [(i, p, assess(p, self.profile)) for i, p in enumerate(products)]
        return [(p, s) for _, p, s in sorted(triples, key=key)]

    # ------------------------------------------------------------------ tools

    async def search_catalog(
        self, query: str, brand_preference: str | None = None, organic_only: bool = False
    ) -> dict[str, Any]:
        products = await self.merchant.search_items(
            query, brand_preference=brand_preference, organic_only=organic_only, limit=10
        )
        ranked = self._rank(products, brand_preference)
        results = [self._product_view(p, s) for p, s in ranked]

        warnings = [f"{p.name}: {w}" for p, s in ranked for w in s.warnings]
        await self.emitter.emit({"event": "SEARCH_RESULTS", "query": query, "results": results})

        if not results:
            return {
                "status": "no_results",
                "results": [],
                "warnings": [],
                "spoken_options": [],
                "say": f"I couldn't find anything for {query}. Could you describe it differently?",
            }

        spoken = [
            {"sku": p.sku, "name": p.name, "price": float(p.price), "size": p.size_label}
            for p, s in ranked
            if not s.allergen_conflict
        ][:MAX_SPOKEN_OPTIONS]

        say = f"I found {len(results)} options for {query} and put them on your screen."
        conflicts = [p for p, s in ranked if s.allergen_conflict]
        if conflicts:
            allergies = ", ".join(self.profile.allergies)
            say = (
                f"Heads up: {len(conflicts)} of them conflict with your {allergies} allergy, "
                f"and I've flagged them on screen. " + say
            )
        for i, opt in enumerate(spoken):
            piece = f" {'Top pick' if i == 0 else 'Or'}: {opt['name']}, {_usd(opt['price'])}."
            if len(say) + len(piece) > MAX_SAY_CHARS:
                spoken = spoken[:i]
                break
            say += piece

        return {
            "status": "ok",
            "results": results,
            "warnings": warnings,
            "spoken_options": spoken,
            "say": say,
        }

    async def add_to_cart(self, sku: str, quantity: float, unit: str) -> dict[str, Any]:
        product = await self.merchant.get_item(sku)
        if product is None:
            return {"status": "error", "error": "SKU_NOT_FOUND", "say": "I couldn't find that item. Let me search again."}

        safety = assess(product, self.profile)
        if safety.allergen_conflict:
            await self.emitter.emit(
                {"event": "SAFETY_WARNING", "sku": sku, "name": product.name, "warnings": safety.warnings}
            )
            return {
                "status": "blocked",
                "error": "ALLERGEN_CONFLICT",
                "warnings": safety.warnings,
                "say": f"I didn't add {product.name}. {safety.warnings[0]} Want me to find a safe alternative?",
            }

        try:
            result = await self.carts.add_item(self.session_id, sku=sku, quantity=quantity, unit=unit)
        except CartError as exc:
            return self._err(exc)
        payload = await self._emit_mutation(result)

        item, res = result.item, result.resolution
        if item.unit == "lb":
            say = f"Added about {_qty(res.quantity)} lb of {product.name}." if res.estimated else (
                f"Added {_qty(res.quantity)} lb of {product.name}."
            )
        else:
            say = f"Added {_qty(res.quantity)} × {product.name} ({product.size_label})."
        if res.rounded_up:
            say += f" I rounded up to whole packages since it's sold as {product.size_label}."
        if res.estimated:
            say += " That weight is an estimate; you'll pay for the actual weight."
        if safety.diet_conflict:
            say += " Note: " + " ".join(safety.warnings)
        say += f" Your cart total is {_usd(result.cart.total)}."

        return {
            "status": "ok",
            "action": result.action,
            "item": payload["item"],
            "cart_total": payload["cart_total"],
            "warnings": safety.warnings,
            "say": say,
        }

    async def remove_from_cart(self, sku: str) -> dict[str, Any]:
        try:
            result = await self.carts.remove_item(self.session_id, sku=sku)
        except CartError as exc:
            return self._err(exc)
        payload = await self._emit_mutation(result)
        return {
            "status": "ok",
            "action": "REMOVE",
            "item": payload["item"],
            "cart_total": payload["cart_total"],
            "say": f"Removed {result.item.name}. Your total is now {_usd(result.cart.total)}.",
        }

    async def request_substitutions(self, sku: str) -> dict[str, Any]:
        original = await self.merchant.get_item(sku)
        if original is None:
            return {"status": "error", "error": "SKU_NOT_FOUND", "say": "I couldn't find that item."}

        cart = await self.carts.get(self.session_id)
        needed = cart.items[sku].quantity if cart and sku in cart.items else 1
        candidates = await self.merchant.search_items(original.category.replace("_", " "), limit=50)

        scored: list[tuple[float, Product, SafetyAssessment]] = []
        for p in candidates:
            if p.sku == sku or p.category != original.category:
                continue
            safety = assess(p, self.profile)
            if safety.allergen_conflict:
                continue
            if not (await self.merchant.check_stock(p.sku, needed)).available:
                continue
            score = 2.0 * len(set(p.attributes) & set(original.attributes))
            if original.organic:
                score += 3.0 if p.organic else 0.0
            elif p.organic:
                score += 0.5
            if p.brand == original.brand:
                score += 1.0
            if original.price:
                score -= float(abs(p.price - original.price) / original.price)
            if safety.diet_conflict:
                score -= 5.0
            scored.append((score, p, safety))

        scored.sort(key=lambda t: t[0], reverse=True)
        options = [self._product_view(p, s) | {"category": p.category} for _, p, s in scored[:2]]
        in_stock = (await self.merchant.check_stock(sku, needed)).available

        await self.emitter.emit(
            {
                "event": "SUBSTITUTIONS_OFFERED",
                "original_sku": sku,
                "original_name": original.name,
                "original_in_stock": in_stock,
                "options": options,
            }
        )
        if not options:
            return {"status": "no_options", "options": [], "say": f"I couldn't find a good substitute for {original.name}."}

        lead = f"{original.name} is out of stock. " if not in_stock else ""
        names = " or ".join(f"{o['name']} at {_usd(o['price'])}" for o in options)
        return {
            "status": "ok",
            "original_in_stock": in_stock,
            "options": options,
            "say": f"{lead}I put {len(options)} alternatives on your screen: {names}.",
        }

    async def checkout_cart(self, confirm: bool) -> dict[str, Any]:
        outcome = await self.checkout_service.checkout(self.session_id, self.profile, confirm=confirm)
        for change in outcome.price_changes:
            await self._emit_mutation(change)

        data = outcome.to_dict()
        slot = data["delivery_slot"]
        if outcome.status == "needs_confirmation":
            await self.emitter.emit({"event": "CHECKOUT_PREVIEW", **data})
            say = (
                f"Your total is {_usd(outcome.total)}"
                + (f" including a {_usd(outcome.delivery_fee)} delivery fee" if outcome.delivery_fee else "")
                + f", delivered {slot['window']}. Shall I place the order?"
            )
        elif outcome.status == "completed":
            await self.emitter.emit({"event": "CHECKOUT_COMPLETED", **data})
            say = f"Done! Your order is placed for {_usd(outcome.total)}, arriving {slot['window'] if slot else 'soon'}."
        elif outcome.status == "price_changed":
            await self.emitter.emit({"event": "CHECKOUT_PREVIEW", **data})
            say = f"Some prices changed, so your new total is {_usd(outcome.total)}. Should I go ahead?"
        elif outcome.status == "out_of_stock":
            await self.emitter.emit({"event": "ITEMS_UNAVAILABLE", "skus": outcome.skus})
            say = "Some items just went out of stock. Want me to find substitutes?"
        else:
            say = outcome.message
        return data | {"say": say}

    # ------------------------------------------------------------ client events

    async def set_quantity(self, sku: str, quantity: float) -> dict[str, Any]:
        try:
            result = await self.carts.set_quantity(self.session_id, sku=sku, quantity=quantity)
        except CartError as exc:
            return self._err(exc)
        payload = await self._emit_mutation(result)
        return {"status": "ok", "item": payload["item"], "cart_total": payload["cart_total"]}

    async def accept_substitute(self, original_sku: str, substitute_sku: str) -> dict[str, Any]:
        cart = await self.carts.get(self.session_id)
        original = cart.items.get(original_sku) if cart else None
        substitute = await self.merchant.get_item(substitute_sku)
        if original is None or substitute is None:
            return {"status": "error", "error": "NOT_IN_CART", "say": "That swap isn't possible."}
        if assess(substitute, self.profile).allergen_conflict:
            return await self.add_to_cart(substitute_sku, 1, "each")  # emits SAFETY_WARNING, adds nothing

        quantity, unit = original.quantity, original.unit
        if original.unit == "lb" and substitute.sold_by == "package":
            quantity, unit = 1, "each"
        removed = await self.remove_from_cart(original_sku)
        if removed["status"] != "ok":
            return removed
        added = await self.add_to_cart(substitute_sku, quantity, unit)
        if added["status"] != "ok":  # put the original back rather than lose it
            restored = await self.carts.add_item(
                self.session_id, sku=original_sku, quantity=original.quantity, unit=original.unit
            )
            await self._emit_mutation(restored)
        return added

    async def cart_snapshot(self) -> dict[str, Any]:
        cart = await self.carts.get(self.session_id)
        payload = {"event": "CART_SNAPSHOT", **(cart.to_wire() if cart else {"items": [], "cart_total": 0.0})}
        await self.emitter.emit(payload)
        return payload
