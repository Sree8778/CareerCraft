"""In-memory merchant adapters.

`MockMerchantAdapter` holds the catalog, stock, pricing and order logic.
`MockKrogerAdapter` and `MockInstacartAdapter` build that catalog by parsing
payloads shaped like the Kroger Product API and Instacart Connect catalog
responses respectively, so swapping in a real HTTP client only replaces the
"fetch raw payload" step.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from src.models.schemas import (
    DeliverySlot,
    OrderConfirmation,
    OrderRequest,
    Product,
    StockStatus,
)
from src.services.merchants.base import BaseMerchantAdapter, MerchantError, tokenize
from src.services.merchants.seed import SEED_CATALOG

_SIZE_UNITS = {"gal": "gal", "fl_oz": "fl_oz", "fl oz": "fl_oz", "oz": "oz", "lb": "lb", "ct": "ct"}


def parse_size(size: str) -> tuple[float, str]:
    """'1/2 gal' -> (0.5, 'gal'); '5.3 oz' -> (5.3, 'oz'); '52 fl oz' -> (52, 'fl_oz')."""
    amount, _, unit = size.strip().partition(" ")
    if "/" in amount:
        num, den = amount.split("/")
        value = float(num) / float(den)
    else:
        value = float(amount)
    unit = unit.strip().lower()
    if unit not in _SIZE_UNITS:
        raise MerchantError(f"Unrecognised package size {size!r}")
    return value, _SIZE_UNITS[unit]


class MockMerchantAdapter(BaseMerchantAdapter):
    name = "mock"
    order_prefix = "MK-"
    default_stock = 50

    def __init__(self, products: list[Product] | None = None) -> None:
        products = products if products is not None else self._load_catalog()
        self._products: dict[str, Product] = {p.sku: p for p in products}
        self._stock: dict[str, float] = {sku: self.default_stock for sku in self._products}
        self._booked_slots: set[str] = set()
        self.orders: list[OrderConfirmation] = []

    # -- seeding -----------------------------------------------------------

    def _load_catalog(self) -> list[Product]:
        return [self._parse(self._to_vendor_payload(row)) for row in SEED_CATALOG]

    def _to_vendor_payload(self, row: dict[str, Any]) -> dict[str, Any]:
        return row

    def _parse(self, raw: dict[str, Any]) -> Product:
        size, uom = parse_size(raw["size"])
        return Product(
            merchant=self.name,
            unit_size=size,
            unit_of_measure=uom,
            **{k: v for k, v in raw.items() if k != "size"},
        )

    # -- test / ops hooks ----------------------------------------------------

    def set_stock(self, sku: str, quantity: float) -> None:
        self._require(sku)
        self._stock[sku] = quantity

    def set_price(self, sku: str, price: str | Decimal) -> None:
        product = self._require(sku)
        self._products[sku] = product.model_copy(update={"price": Decimal(str(price))})

    def _require(self, sku: str) -> Product:
        if sku not in self._products:
            raise KeyError(sku)
        return self._products[sku]

    # -- BaseMerchantAdapter -----------------------------------------------

    async def search_items(
        self,
        query: str,
        *,
        brand_preference: str | None = None,
        organic_only: bool = False,
        limit: int = 10,
    ) -> list[Product]:
        q = tokenize(query)
        if not q:
            return []
        brand_pref = brand_preference.lower().strip() if brand_preference else None

        scored: list[tuple[tuple, Product]] = []
        for p in self._products.values():
            if organic_only and not p.organic:
                continue
            text = tokenize(" ".join([p.name, p.brand, p.category, *p.keywords, *p.attributes]).replace("_", " "))
            score = len(q & text) / len(q)
            if score < 0.5:
                continue
            brand_match = bool(brand_pref) and brand_pref in p.brand.lower()
            scored.append(((brand_match, score, -float(p.price)), p))

        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [p for _, p in scored[:limit]]

    async def get_item(self, sku: str) -> Product | None:
        return self._products.get(sku)

    async def check_stock(self, sku: str, quantity: float = 1) -> StockStatus:
        self._require(sku)
        on_hand = self._stock.get(sku, 0)
        return StockStatus(sku=sku, available=on_hand >= quantity, quantity_available=on_hand)

    async def get_delivery_slots(self, zip_code: str | None) -> list[DeliverySlot]:
        tomorrow = (datetime.now(timezone.utc) + timedelta(days=1)).replace(minute=0, second=0, microsecond=0)
        slots = []
        for hour in (9, 11, 13, 15, 17, 19):
            start = tomorrow.replace(hour=hour)
            slot_id = f"slot-{start:%Y%m%d-%H}"
            if slot_id in self._booked_slots:
                continue
            fee = Decimal("0.00") if hour in (13, 15) else Decimal("3.99")
            slots.append(DeliverySlot(slot_id=slot_id, start=start, end=start + timedelta(hours=2), fee=fee))
        return slots

    async def create_order(self, order: OrderRequest) -> OrderConfirmation:
        slots = {s.slot_id: s for s in await self.get_delivery_slots(None)}
        slot = slots.get(order.delivery_slot_id)
        if slot is None:
            raise ValueError(f"Delivery slot {order.delivery_slot_id!r} is not available")
        for line in order.lines:
            stock = await self.check_stock(line.sku, line.quantity)
            if not stock.available:
                raise MerchantError(f"{line.sku} is out of stock")
        for line in order.lines:
            self._stock[line.sku] -= line.quantity
        confirmation = OrderConfirmation(
            order_id=f"{self.order_prefix}{uuid.uuid4().hex[:10].upper()}",
            merchant=self.name,
            status="confirmed",
            delivery_slot=slot,
        )
        self.orders.append(confirmation)
        return confirmation


class MockKrogerAdapter(MockMerchantAdapter):
    """Simulates the Kroger Product API (`/v1/products`) and Cart API."""

    name = "kroger"
    order_prefix = "KR-"

    def _to_vendor_payload(self, row: dict[str, Any]) -> dict[str, Any]:
        by_weight = row.get("sold_by") == "weight"
        return {
            "productId": row["sku"],
            "brand": row["brand"],
            "description": row["name"],
            "categories": [row["category"]],
            "items": [
                {
                    "itemId": row["sku"],
                    "size": row["size"],
                    "soldBy": "WEIGHT" if by_weight else "UNIT",
                    "price": {"regular": float(row["price"]), "promo": 0},
                    "averageWeightPerUnit": row.get("avg_weight_lb"),
                }
            ],
            "nutrition": {
                "allergens": row.get("allergens", []),
                "mayContain": row.get("may_contain", []),
                "dietaryTags": row.get("dietary_tags", []),
            },
            "flags": {"organic": row.get("organic", False), "privateLabel": row.get("store_brand", False)},
            "searchTerms": row.get("keywords", []),
            "attributes": row.get("attributes", []),
        }

    def _parse(self, raw: dict[str, Any]) -> Product:
        item = raw["items"][0]
        size, uom = parse_size(item["size"])
        return Product(
            sku=raw["productId"],
            merchant=self.name,
            name=raw["description"],
            brand=raw["brand"],
            category=raw["categories"][0],
            price=Decimal(str(item["price"]["promo"] or item["price"]["regular"])),
            unit_size=size,
            unit_of_measure=uom,
            sold_by="weight" if item["soldBy"] == "WEIGHT" else "package",
            avg_weight_lb=item.get("averageWeightPerUnit"),
            organic=raw["flags"]["organic"],
            store_brand=raw["flags"]["privateLabel"],
            allergens=raw["nutrition"]["allergens"],
            may_contain=raw["nutrition"]["mayContain"],
            dietary_tags=raw["nutrition"]["dietaryTags"],
            attributes=raw["attributes"],
            keywords=raw["searchTerms"],
        )


class MockInstacartAdapter(MockMerchantAdapter):
    """Simulates Instacart Connect catalog + order endpoints (prices in cents)."""

    name = "instacart"
    order_prefix = "IC-"

    def _to_vendor_payload(self, row: dict[str, Any]) -> dict[str, Any]:
        by_weight = row.get("sold_by") == "weight"
        return {
            "id": row["sku"],
            "name": row["name"],
            "brand_name": row["brand"],
            "department": row["category"],
            "price_cents": int(round(float(row["price"]) * 100)),
            "pricing_unit": "lb" if by_weight else "each",
            "size": row["size"],
            "average_weight_lb": row.get("avg_weight_lb"),
            "attributes": {
                "organic": row.get("organic", False),
                "store_brand": row.get("store_brand", False),
                "allergens": row.get("allergens", []),
                "may_contain": row.get("may_contain", []),
                "dietary": row.get("dietary_tags", []),
                "tags": row.get("attributes", []),
            },
            "search_keywords": row.get("keywords", []),
        }

    def _parse(self, raw: dict[str, Any]) -> Product:
        size, uom = parse_size(raw["size"])
        attrs = raw["attributes"]
        return Product(
            sku=raw["id"],
            merchant=self.name,
            name=raw["name"],
            brand=raw["brand_name"],
            category=raw["department"],
            price=Decimal(raw["price_cents"]) / 100,
            unit_size=size,
            unit_of_measure=uom,
            sold_by="weight" if raw["pricing_unit"] == "lb" else "package",
            avg_weight_lb=raw.get("average_weight_lb"),
            organic=attrs["organic"],
            store_brand=attrs["store_brand"],
            allergens=attrs["allergens"],
            may_contain=attrs["may_contain"],
            dietary_tags=attrs["dietary"],
            attributes=attrs["tags"],
            keywords=raw["search_keywords"],
        )
