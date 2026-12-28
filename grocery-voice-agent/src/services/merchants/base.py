from __future__ import annotations

import re
from abc import ABC, abstractmethod

from src.models.schemas import DeliverySlot, OrderConfirmation, OrderRequest, Product, StockStatus


class MerchantError(RuntimeError):
    pass


class BaseMerchantAdapter(ABC):
    """Contract every grocery merchant integration must satisfy."""

    name: str

    @abstractmethod
    async def search_items(
        self,
        query: str,
        *,
        brand_preference: str | None = None,
        organic_only: bool = False,
        limit: int = 10,
    ) -> list[Product]: ...

    @abstractmethod
    async def get_item(self, sku: str) -> Product | None: ...

    @abstractmethod
    async def check_stock(self, sku: str, quantity: float = 1) -> StockStatus: ...

    @abstractmethod
    async def get_delivery_slots(self, zip_code: str | None) -> list[DeliverySlot]: ...

    @abstractmethod
    async def create_order(self, order: OrderRequest) -> OrderConfirmation: ...

    async def get_items(self, skus: list[str]) -> dict[str, Product]:
        found = {}
        for sku in skus:
            product = await self.get_item(sku)
            if product is not None:
                found[sku] = product
        return found


_TOKEN = re.compile(r"[a-z0-9]+")


def tokenize(text: str) -> set[str]:
    """Lowercase word tokens with naive English singularisation."""
    tokens = set()
    for tok in _TOKEN.findall(text.lower()):
        if len(tok) > 3 and tok.endswith("ies"):
            tok = tok[:-3] + "y"
        elif len(tok) > 3 and tok.endswith("s") and not tok.endswith("ss"):
            tok = tok[:-1]
        tokens.add(tok)
    return tokens
