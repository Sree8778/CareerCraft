"""Behavioural tests for the agent's function tools.

The tools are exercised through `GroceryToolkit`, the LiveKit-independent
core that `voice_worker.GroceryAgent` binds as `@function_tool`s, so these
tests cover exactly what the LLM can call.
"""

from __future__ import annotations

import pytest

from tests.conftest import money

HORIZON_HALF_GAL = "MILK-HORIZON-ORG-WHOLE-HG"  # 0.5 gal, $4.79
KROGER_GALLON = "MILK-KROGER-WHOLE-GAL"  # 1 gal, $3.49
SILK_ALMOND = "MILK-SILK-ALMOND-HG"  # 0.5 gal, $3.79, tree nut
SOURDOUGH = "BREAD-LABREA-SOURDOUGH"  # 24 oz loaf, $5.49
VITAL_EGGS = "EGGS-VITAL-PASTURE-12"  # 12 ct, $7.99
HONEYCRISP = "APPLE-HONEYCRISP-LB"  # $2.99 / lb, ~0.5 lb each
CHOBANI_PLAIN = "YOGURT-CHOBANI-PLAIN-32"  # 32 oz, $5.99
JIF = "PB-JIF-CREAMY-16"  # peanut


# --------------------------------------------------------------------------
# US unit parsing & totals
# --------------------------------------------------------------------------


class TestAddToCartUnits:
    async def test_gallons_convert_to_half_gallon_cartons(self, toolkit, emitter):
        result = await toolkit.add_to_cart(HORIZON_HALF_GAL, 1, "gallon")

        assert result["status"] == "ok"
        assert result["item"]["quantity"] == 2  # two half-gallon cartons
        assert money(result["cart_total"]) == money("9.58")
        assert emitter.of("CART_MUTATED")[-1]["cart_total"] == pytest.approx(9.58)

    @pytest.mark.parametrize(
        "quantity,unit,expected_qty",
        [
            (2, "gallons", 2),
            (1, "gal", 1),
            (0.5, "gallon", 1),  # can't buy half a jug: round up
            (128, "fl oz", 1),
            (64, "oz", 1),  # spoken "oz" for a liquid means fluid ounces
            (4, "quarts", 1),
            (1, "half gallon", 1),
            (2, "jugs", 2),
        ],
    )
    async def test_volume_aliases(self, toolkit, quantity, unit, expected_qty):
        result = await toolkit.add_to_cart(KROGER_GALLON, quantity, unit)
        assert result["status"] == "ok", result
        assert result["item"]["quantity"] == expected_qty

    async def test_rounding_up_is_reported_to_the_user(self, toolkit):
        result = await toolkit.add_to_cart(KROGER_GALLON, 0.5, "gallon")
        assert "round" in result["say"].lower()

    async def test_produce_by_the_pound(self, toolkit):
        result = await toolkit.add_to_cart(HONEYCRISP, 3, "lbs")

        assert result["status"] == "ok"
        assert result["item"]["unit"] == "lb"
        assert result["item"]["quantity"] == pytest.approx(3.0)
        assert money(result["item"]["line_total"]) == money("8.97")
        assert result["item"]["estimated"] is False

    async def test_produce_in_ounces_converts_to_pounds(self, toolkit):
        result = await toolkit.add_to_cart(HONEYCRISP, 24, "oz")

        assert result["item"]["quantity"] == pytest.approx(1.5)
        # 1.5 lb * $2.99 = $4.485 -> rounds half-up to $4.49
        assert money(result["item"]["line_total"]) == money("4.49")

    async def test_produce_by_count_is_an_estimated_weight(self, toolkit):
        result = await toolkit.add_to_cart(HONEYCRISP, 4, "each")

        assert result["item"]["quantity"] == pytest.approx(2.0)  # 4 x ~0.5 lb
        assert result["item"]["estimated"] is True
        assert money(result["item"]["line_total"]) == money("5.98")
        assert "estimate" in result["say"].lower()

    async def test_dozen_eggs(self, toolkit):
        result = await toolkit.add_to_cart(VITAL_EGGS, 1, "dozen")
        assert result["item"]["quantity"] == 1
        assert money(result["cart_total"]) == money("7.99")

    async def test_eighteen_eggs_rounds_up_to_two_cartons(self, toolkit):
        result = await toolkit.add_to_cart(VITAL_EGGS, 18, "eggs")
        assert result["item"]["quantity"] == 2
        assert money(result["cart_total"]) == money("15.98")

    async def test_incompatible_unit_is_rejected_without_mutation(self, toolkit, emitter):
        result = await toolkit.add_to_cart(KROGER_GALLON, 2, "lbs")

        assert result["status"] == "error"
        assert result["error"] == "INCOMPATIBLE_UNIT"
        assert emitter.of("CART_MUTATED") == []

    @pytest.mark.parametrize("bad_qty", [0, -1, float("nan")])
    async def test_non_positive_quantity_is_rejected(self, toolkit, emitter, bad_qty):
        result = await toolkit.add_to_cart(KROGER_GALLON, bad_qty, "gallon")
        assert result["status"] == "error"
        assert emitter.of("CART_MUTATED") == []

    async def test_unknown_unit_is_rejected(self, toolkit):
        result = await toolkit.add_to_cart(KROGER_GALLON, 1, "bushels")
        assert result["error"] == "UNKNOWN_UNIT"

    async def test_unknown_sku(self, toolkit, emitter):
        result = await toolkit.add_to_cart("NOPE-123", 1, "each")
        assert result["error"] == "SKU_NOT_FOUND"
        assert emitter.payloads == []

    async def test_multi_item_total_is_exact(self, toolkit):
        await toolkit.add_to_cart(KROGER_GALLON, 1, "gallon")  # 3.49
        await toolkit.add_to_cart(SOURDOUGH, 1, "loaf")  # 5.49
        await toolkit.add_to_cart(CHOBANI_PLAIN, 2, "tubs")  # 11.98
        result = await toolkit.add_to_cart(HONEYCRISP, 2.5, "pounds")  # 7.475 -> 7.48

        assert money(result["cart_total"]) == money("28.44")


# --------------------------------------------------------------------------
# WebRTC data channel payloads
# --------------------------------------------------------------------------


class TestCartMutationPayloads:
    async def test_add_emits_spec_shaped_payload(self, toolkit, emitter):
        await toolkit.add_to_cart(SOURDOUGH, 1, "loaf")

        [payload] = emitter.of("CART_MUTATED")
        assert payload["event"] == "CART_MUTATED"
        assert payload["action"] == "ADD"
        assert payload["cart_total"] == pytest.approx(5.49)
        assert isinstance(payload["cart_total"], float)
        item = payload["item"]
        assert item["sku"] == SOURDOUGH
        assert item["name"] == "La Brea Bakery Sourdough Loaf"
        assert item["quantity"] == 1
        assert item["unit_price"] == pytest.approx(5.49)
        assert item["line_total"] == pytest.approx(5.49)

    async def test_payload_is_json_serialisable(self, toolkit, emitter):
        import json

        await toolkit.add_to_cart(HONEYCRISP, 1.25, "lb")
        json.dumps(emitter.payloads)  # Decimals must not leak onto the wire

    async def test_adding_same_sku_again_is_an_update(self, toolkit, emitter):
        await toolkit.add_to_cart(VITAL_EGGS, 1, "dozen")
        await toolkit.add_to_cart(VITAL_EGGS, 1, "dozen")

        first, second = emitter.of("CART_MUTATED")
        assert (first["action"], second["action"]) == ("ADD", "UPDATE")
        assert second["item"]["quantity"] == 2
        assert second["cart_total"] == pytest.approx(15.98)

    async def test_versions_increase_monotonically(self, toolkit, emitter):
        await toolkit.add_to_cart(VITAL_EGGS, 1, "dozen")
        await toolkit.add_to_cart(SOURDOUGH, 1, "loaf")
        await toolkit.remove_from_cart(VITAL_EGGS)
        versions = [p["cart_version"] for p in emitter.of("CART_MUTATED")]
        assert versions == sorted(versions) and len(set(versions)) == 3

    async def test_remove_emits_remove_and_lowers_total(self, toolkit, emitter):
        await toolkit.add_to_cart(VITAL_EGGS, 1, "dozen")
        await toolkit.add_to_cart(SOURDOUGH, 1, "loaf")

        result = await toolkit.remove_from_cart(VITAL_EGGS)

        assert result["status"] == "ok"
        payload = emitter.of("CART_MUTATED")[-1]
        assert payload["action"] == "REMOVE"
        assert payload["item"]["sku"] == VITAL_EGGS
        assert payload["cart_total"] == pytest.approx(5.49)

    async def test_removing_missing_item_emits_nothing(self, toolkit, emitter):
        result = await toolkit.remove_from_cart(VITAL_EGGS)
        assert result["error"] == "NOT_IN_CART"
        assert emitter.of("CART_MUTATED") == []

    async def test_payload_total_matches_persisted_cart(self, toolkit, emitter, cart_service):
        await toolkit.add_to_cart(HORIZON_HALF_GAL, 2, "gallons")
        await toolkit.add_to_cart(HONEYCRISP, 3, "lb")
        cart = await cart_service.get("sess-1")
        assert emitter.of("CART_MUTATED")[-1]["cart_total"] == float(cart.total)


# --------------------------------------------------------------------------
# Dietary restrictions & allergens
# --------------------------------------------------------------------------


class TestDietarySafety:
    async def test_peanut_allergy_flags_peanut_butter(self, make_toolkit, peanut_profile, emitter):
        tk = await make_toolkit(peanut_profile)

        result = await tk.search_catalog("peanut butter")

        flagged = {r["sku"] for r in result["results"] if r["allergen_conflict"]}
        assert JIF in flagged
        assert result["warnings"], "agent must be told to warn the user"
        assert "peanut" in result["say"].lower()

    async def test_warning_reaches_the_screen(self, make_toolkit, peanut_profile, emitter):
        tk = await make_toolkit(peanut_profile)
        await tk.search_catalog("peanut butter")

        [screen] = emitter.of("SEARCH_RESULTS")
        jif = next(r for r in screen["results"] if r["sku"] == JIF)
        assert jif["allergen_conflict"] is True
        assert any("peanut" in w.lower() for w in jif["warnings"])

    async def test_safe_alternatives_rank_above_conflicts(self, make_toolkit, peanut_profile):
        tk = await make_toolkit(peanut_profile)
        result = await tk.search_catalog("peanut butter")
        conflicts = [r["allergen_conflict"] for r in result["results"]]
        assert conflicts == sorted(conflicts), "safe items first, conflicts last"
        assert result["results"][0]["sku"] == "SUNBUTTER-16"

    async def test_may_contain_traces_are_warned(self, make_toolkit, peanut_profile):
        tk = await make_toolkit(peanut_profile)
        result = await tk.search_catalog("granola bar")
        kind = next(r for r in result["results"] if r["sku"] == "GRANOLA-KIND-HONEY-OAT")
        assert kind["allergen_conflict"] is True
        assert any("may contain" in w.lower() for w in kind["warnings"])

    async def test_peanut_allergy_does_not_flag_tree_nuts(self, make_toolkit, peanut_profile):
        tk = await make_toolkit(peanut_profile)
        result = await tk.search_catalog("almond milk")
        silk = next(r for r in result["results"] if r["sku"] == SILK_ALMOND)
        assert silk["allergen_conflict"] is False

    async def test_tree_nut_allergy_flags_almond_milk(self, make_toolkit, profile):
        tk = await make_toolkit(profile.model_copy(update={"allergies": ["Tree Nuts"]}))
        result = await tk.search_catalog("almond milk")
        silk = next(r for r in result["results"] if r["sku"] == SILK_ALMOND)
        assert silk["allergen_conflict"] is True

    async def test_vegan_flag_warns_on_dairy(self, make_toolkit, profile):
        tk = await make_toolkit(profile.model_copy(update={"dietary_flags": ["vegan"]}))
        result = await tk.search_catalog("greek yogurt")
        chobani = next(r for r in result["results"] if r["sku"] == CHOBANI_PLAIN)
        assert chobani["diet_conflict"] is True
        assert any("vegan" in w.lower() for w in chobani["warnings"])

    async def test_adding_an_allergen_item_is_blocked(self, make_toolkit, peanut_profile, emitter):
        tk = await make_toolkit(peanut_profile)

        result = await tk.add_to_cart(JIF, 1, "jar")

        assert result["status"] == "blocked"
        assert result["error"] == "ALLERGEN_CONFLICT"
        assert emitter.of("CART_MUTATED") == []
        assert emitter.of("SAFETY_WARNING")

    async def test_no_allergies_means_no_flags(self, toolkit):
        result = await toolkit.search_catalog("peanut butter")
        assert not any(r["allergen_conflict"] for r in result["results"])
        assert result["warnings"] == []


# --------------------------------------------------------------------------
# Search behaviour (voice UX: never recite long menus)
# --------------------------------------------------------------------------


class TestSearchCatalog:
    async def test_organic_only_filters(self, toolkit):
        result = await toolkit.search_catalog("milk", organic_only=True)
        assert result["results"]
        assert all(r["organic"] for r in result["results"])

    async def test_explicit_brand_preference_ranks_first(self, toolkit):
        result = await toolkit.search_catalog("eggs", brand_preference="Vital Farms")
        assert result["results"][0]["brand"] == "Vital Farms"

    async def test_profile_brand_preference_is_used(self, make_toolkit, profile):
        tk = await make_toolkit(profile.model_copy(update={"brand_preferences": {"yogurt": "Chobani"}}))
        result = await tk.search_catalog("greek yogurt")
        assert result["results"][0]["brand"] == "Chobani"

    async def test_store_brand_preference(self, make_toolkit, profile):
        tk = await make_toolkit(profile.model_copy(update={"prefers_store_brand": True}))
        result = await tk.search_catalog("eggs")
        assert result["results"][0]["store_brand"] is True

    async def test_voice_summary_is_short_but_screen_gets_everything(self, toolkit, emitter):
        result = await toolkit.search_catalog("milk")
        screen = emitter.of("SEARCH_RESULTS")[-1]

        assert len(screen["results"]) == len(result["results"]) >= 4
        assert len(result["spoken_options"]) <= 3
        assert len(result["say"]) < 300

    async def test_no_results(self, toolkit, emitter):
        result = await toolkit.search_catalog("dragonfruit kombucha")
        assert result["results"] == []
        assert result["status"] == "no_results"


# --------------------------------------------------------------------------
# Substitutions
# --------------------------------------------------------------------------


class TestSubstitutions:
    async def test_out_of_stock_item_gets_two_alternatives(self, toolkit, merchant, emitter):
        merchant.set_stock(VITAL_EGGS, 0)

        result = await toolkit.request_substitutions(VITAL_EGGS)

        assert result["status"] == "ok"
        assert len(result["options"]) == 2
        skus = [o["sku"] for o in result["options"]]
        assert VITAL_EGGS not in skus
        assert all(o["category"] == "eggs" for o in result["options"])
        [screen] = emitter.of("SUBSTITUTIONS_OFFERED")
        assert screen["original_sku"] == VITAL_EGGS
        assert [o["sku"] for o in screen["options"]] == skus

    async def test_substitutes_skip_out_of_stock_and_allergens(self, make_toolkit, peanut_profile, merchant):
        tk = await make_toolkit(peanut_profile)
        merchant.set_stock("PB-ST-ORG-CREAMY-16", 0)
        result = await tk.request_substitutions(JIF)
        for opt in result["options"]:
            assert opt["allergen_conflict"] is False
            assert opt["sku"] != "PB-ST-ORG-CREAMY-16"

    async def test_pasture_raised_prefers_similar_quality(self, toolkit):
        result = await toolkit.request_substitutions(VITAL_EGGS)
        # A premium pasture-raised/organic carton is a better swap than the cheapest.
        assert result["options"][0]["sku"] in {
            "EGGS-ST-ORG-PASTURE-12",
            "EGGS-PETEANDGERRYS-ORG-12",
        }

    async def test_unknown_sku(self, toolkit):
        result = await toolkit.request_substitutions("NOPE")
        assert result["error"] == "SKU_NOT_FOUND"


# --------------------------------------------------------------------------
# Checkout
# --------------------------------------------------------------------------


class TestCheckout:
    async def _fill(self, tk):
        await tk.add_to_cart(KROGER_GALLON, 1, "gallon")
        await tk.add_to_cart(SOURDOUGH, 1, "loaf")

    async def test_unconfirmed_checkout_only_previews(self, toolkit, payments, emitter):
        await self._fill(toolkit)
        result = await toolkit.checkout_cart(confirm=False)

        assert result["status"] == "needs_confirmation"
        assert money(result["total"]) == money("8.98")
        assert payments.charges == []
        assert emitter.of("CHECKOUT_PREVIEW")

    async def test_confirmed_checkout_charges_and_books(self, toolkit, payments, emitter, cart_service):
        await self._fill(toolkit)
        result = await toolkit.checkout_cart(confirm=True)

        assert result["status"] == "completed", result
        [charge] = payments.charges
        assert charge["amount_cents"] == 898
        assert charge["currency"] == "usd"
        assert charge["customer_id"] == "cus_test_123"
        assert result["order_id"].startswith("KR-")
        assert result["delivery_slot"]["window"]
        assert emitter.of("CHECKOUT_COMPLETED")
        cart = await cart_service.get("sess-1")
        assert cart.status == "checked_out"

    async def test_cart_is_frozen_after_checkout(self, toolkit):
        await self._fill(toolkit)
        await toolkit.checkout_cart(confirm=True)
        result = await toolkit.add_to_cart(VITAL_EGGS, 1, "dozen")
        assert result["error"] == "CART_CLOSED"

    async def test_double_confirm_charges_once(self, toolkit, payments):
        await self._fill(toolkit)
        await toolkit.checkout_cart(confirm=True)
        second = await toolkit.checkout_cart(confirm=True)
        assert len(payments.charges) == 1
        assert second["status"] == "completed"

    async def test_empty_cart(self, toolkit, payments):
        result = await toolkit.checkout_cart(confirm=True)
        assert result["error"] == "EMPTY_CART"
        assert payments.charges == []

    async def test_price_change_blocks_charge_until_reconfirmed(self, toolkit, merchant, payments, emitter):
        await self._fill(toolkit)
        merchant.set_price(SOURDOUGH, "5.99")

        result = await toolkit.checkout_cart(confirm=True)

        assert result["status"] == "price_changed"
        assert money(result["total"]) == money("9.48")
        assert payments.charges == []
        assert emitter.of("CART_MUTATED")[-1]["action"] == "UPDATE"

        again = await toolkit.checkout_cart(confirm=True)
        assert again["status"] == "completed"
        assert payments.charges[0]["amount_cents"] == 948

    async def test_out_of_stock_blocks_charge(self, toolkit, merchant, payments):
        await self._fill(toolkit)
        merchant.set_stock(SOURDOUGH, 0)
        result = await toolkit.checkout_cart(confirm=True)
        assert result["status"] == "out_of_stock"
        assert result["skus"] == [SOURDOUGH]
        assert payments.charges == []

    async def test_missing_payment_method(self, make_toolkit, profile, payments):
        tk = await make_toolkit(profile.model_copy(update={"default_payment_method_id": None}))
        await self._fill(tk)
        result = await tk.checkout_cart(confirm=True)
        assert result["error"] == "NO_PAYMENT_METHOD"
        assert payments.charges == []

    async def test_declined_card_leaves_cart_open(self, toolkit, payments, cart_service):
        await self._fill(toolkit)
        payments.decline_next = True
        result = await toolkit.checkout_cart(confirm=True)
        assert result["error"] == "PAYMENT_FAILED"
        cart = await cart_service.get("sess-1")
        assert cart.status == "active"
