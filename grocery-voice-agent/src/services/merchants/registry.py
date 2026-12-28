from __future__ import annotations

from src.services.merchants.base import BaseMerchantAdapter
from src.services.merchants.mock import MockInstacartAdapter, MockKrogerAdapter

MERCHANTS: dict[str, type[BaseMerchantAdapter]] = {
    "kroger": MockKrogerAdapter,
    "instacart": MockInstacartAdapter,
}


def build_merchant(name: str) -> BaseMerchantAdapter:
    try:
        return MERCHANTS[name]()
    except KeyError:
        raise ValueError(f"Unsupported merchant {name!r}") from None
