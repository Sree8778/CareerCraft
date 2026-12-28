"""Pydantic domain models. Money is always `Decimal` internally and is only
converted to float at the wire boundary (`to_wire`)."""

from __future__ import annotations

from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field, computed_field

CENT = Decimal("0.01")


def to_money(value: Decimal | float | int | str) -> Decimal:
    return Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)


class Product(BaseModel):
    sku: str
    merchant: str
    name: str
    brand: str
    category: str
    price: Decimal  # per package, or per lb when sold_by == "weight"
    unit_size: float  # e.g. 0.5 for a half-gallon carton
    unit_of_measure: str  # "gal", "oz", "fl_oz", "lb", "ct"
    sold_by: Literal["package", "weight"] = "package"
    avg_weight_lb: float | None = None  # for "4 apples" on a by-the-pound item
    organic: bool = False
    store_brand: bool = False
    allergens: list[str] = Field(default_factory=list)
    may_contain: list[str] = Field(default_factory=list)
    dietary_tags: list[str] = Field(default_factory=list)
    attributes: list[str] = Field(default_factory=list)  # "pasture_raised", "greek", ...
    keywords: list[str] = Field(default_factory=list)

    @property
    def size_label(self) -> str:
        if self.sold_by == "weight":
            return "per lb"
        return f"{self.unit_size:g} {self.unit_of_measure.replace('_', ' ')}"

    def to_wire(self) -> dict[str, Any]:
        return {
            "sku": self.sku,
            "name": self.name,
            "brand": self.brand,
            "category": self.category,
            "price": float(self.price),
            "size": self.size_label,
            "sold_by": self.sold_by,
            "organic": self.organic,
            "store_brand": self.store_brand,
        }


class CartItem(BaseModel):
    sku: str
    name: str
    brand: str
    category: str
    quantity: float  # packages, or lbs for weight items
    unit: Literal["each", "lb"]
    unit_price: Decimal
    requested_quantity: float
    requested_unit: str
    estimated: bool = False
    organic: bool = False

    @computed_field  # type: ignore[prop-decorator]
    @property
    def line_total(self) -> Decimal:
        return to_money(self.unit_price * Decimal(str(self.quantity)))

    def to_wire(self) -> dict[str, Any]:
        return {
            "sku": self.sku,
            "name": self.name,
            "brand": self.brand,
            "quantity": self.quantity if self.unit == "lb" else int(self.quantity),
            "unit": self.unit,
            "unit_price": float(self.unit_price),
            "line_total": float(self.line_total),
            "estimated": self.estimated,
            "organic": self.organic,
        }


class Cart(BaseModel):
    session_id: str
    user_id: str
    merchant: str
    items: dict[str, CartItem] = Field(default_factory=dict)
    status: Literal["active", "checking_out", "checked_out"] = "active"
    version: int = 0
    order_id: str | None = None
    checkout_result: dict[str, Any] | None = None  # replayed on duplicate confirms
    updated_at: datetime | None = None

    @property
    def total(self) -> Decimal:
        return to_money(sum((i.line_total for i in self.items.values()), Decimal("0")))

    def to_wire(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "merchant": self.merchant,
            "status": self.status,
            "cart_version": self.version,
            "items": [i.to_wire() for i in self.items.values()],
            "cart_total": float(self.total),
            "order_id": self.order_id,
        }


class UserProfile(BaseModel):
    user_id: str
    display_name: str = ""
    zip_code: str | None = None
    dietary_flags: list[str] = Field(default_factory=list)  # vegan, vegetarian, gluten_free, ...
    allergies: list[str] = Field(default_factory=list)  # peanut, tree_nut, dairy, ...
    brand_preferences: dict[str, str] = Field(default_factory=dict)  # category -> brand
    prefers_organic: bool = False
    prefers_store_brand: bool = False
    # Stripe object IDs only. Card data never touches this service.
    stripe_customer_id: str | None = None
    default_payment_method_id: str | None = None


class CartMutatedEvent(BaseModel):
    event: Literal["CART_MUTATED"] = "CART_MUTATED"
    action: Literal["ADD", "REMOVE", "UPDATE"]
    item: dict[str, Any]
    cart_total: float
    session_id: str
    cart_version: int


# ----- merchant layer -----------------------------------------------------


class StockStatus(BaseModel):
    sku: str
    available: bool
    quantity_available: float


class DeliverySlot(BaseModel):
    slot_id: str
    start: datetime
    end: datetime
    fee: Decimal = Decimal("0")

    @property
    def window(self) -> str:
        return f"{self.start:%a %b %-d}, {self.start:%-I:%M %p}–{self.end:%-I:%M %p}"

    def to_wire(self) -> dict[str, Any]:
        return {
            "slot_id": self.slot_id,
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "window": self.window,
            "fee": float(self.fee),
        }


class OrderLine(BaseModel):
    sku: str
    quantity: float
    unit: str


class OrderRequest(BaseModel):
    session_id: str
    user_id: str
    lines: list[OrderLine]
    delivery_slot_id: str
    payment_reference: str
    total: Decimal


class OrderConfirmation(BaseModel):
    order_id: str
    merchant: str
    status: str
    delivery_slot: DeliverySlot
