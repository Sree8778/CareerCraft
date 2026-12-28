from decimal import Decimal

import pytest

from src.models.schemas import OrderLine, OrderRequest
from src.services.merchants.base import BaseMerchantAdapter
from src.services.merchants.mock import MockInstacartAdapter, MockKrogerAdapter

ADAPTERS = [MockKrogerAdapter, MockInstacartAdapter]

SEED_ITEMS = [
    "organic milk",
    "sourdough",
    "pasture-raised eggs",
    "honeycrisp",
    "chobani",
]


@pytest.mark.parametrize("cls", ADAPTERS)
def test_is_a_merchant_adapter(cls):
    assert issubclass(cls, BaseMerchantAdapter)


@pytest.mark.parametrize("cls", ADAPTERS)
@pytest.mark.parametrize("query", SEED_ITEMS)
async def test_seeded_us_staples_are_searchable(cls, query):
    results = await cls().search_items(query)
    assert results, f"{cls.__name__} has nothing for {query!r}"


async def test_kroger_parses_vendor_payload():
    adapter = MockKrogerAdapter()
    product = await adapter.get_item("MILK-HORIZON-ORG-WHOLE-HG")
    assert product.merchant == "kroger"
    assert product.price == Decimal("4.79")
    assert product.unit_size == 0.5 and product.unit_of_measure == "gal"
    assert product.organic is True
    assert "dairy" in product.allergens


async def test_instacart_parses_cents_and_weight_items():
    adapter = MockInstacartAdapter()
    apples = await adapter.get_item("APPLE-HONEYCRISP-LB")
    assert apples.merchant == "instacart"
    assert apples.sold_by == "weight"
    assert apples.price == Decimal("2.99")
    assert apples.avg_weight_lb == pytest.approx(0.5)


async def test_brand_and_organic_filters():
    adapter = MockKrogerAdapter()
    organic = await adapter.search_items("milk", organic_only=True)
    assert organic and all(p.organic for p in organic)
    branded = await adapter.search_items("eggs", brand_preference="vital farms")
    assert branded[0].brand == "Vital Farms"


@pytest.mark.parametrize("cls", ADAPTERS)
async def test_check_stock(cls):
    adapter = cls()
    ok = await adapter.check_stock("EGGS-VITAL-PASTURE-12", 2)
    assert ok.available is True
    adapter.set_stock("EGGS-VITAL-PASTURE-12", 1)
    short = await adapter.check_stock("EGGS-VITAL-PASTURE-12", 2)
    assert short.available is False and short.quantity_available == 1


@pytest.mark.parametrize("cls,prefix", [(MockKrogerAdapter, "KR-"), (MockInstacartAdapter, "IC-")])
async def test_create_order_books_slot(cls, prefix):
    adapter = cls()
    slots = await adapter.get_delivery_slots("45202")
    assert len(slots) >= 2
    order = await adapter.create_order(
        OrderRequest(
            session_id="s1",
            user_id="u1",
            lines=[OrderLine(sku="BREAD-LABREA-SOURDOUGH", quantity=1, unit="each")],
            delivery_slot_id=slots[0].slot_id,
            payment_reference="pi_123",
            total=Decimal("5.49"),
        )
    )
    assert order.order_id.startswith(prefix)
    assert order.delivery_slot.slot_id == slots[0].slot_id


async def test_create_order_rejects_unknown_slot():
    adapter = MockKrogerAdapter()
    with pytest.raises(ValueError):
        await adapter.create_order(
            OrderRequest(
                session_id="s1",
                user_id="u1",
                lines=[OrderLine(sku="BREAD-LABREA-SOURDOUGH", quantity=1, unit="each")],
                delivery_slot_id="nope",
                payment_reference="pi_123",
                total=Decimal("5.49"),
            )
        )
