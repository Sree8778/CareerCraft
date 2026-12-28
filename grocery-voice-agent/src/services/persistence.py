from __future__ import annotations

from decimal import Decimal

from sqlalchemy.ext.asyncio import async_sessionmaker

from src.models.db import CartItemRow, CartSessionRow
from src.models.schemas import Cart


async def persist_cart_snapshot(sessionmaker: async_sessionmaker, cart: Cart) -> None:
    """Upsert the Redis cart into Postgres (`cart_sessions` + `cart_items`)."""
    async with sessionmaker() as db, db.begin():
        row = await db.get(CartSessionRow, cart.session_id)
        if row is None:
            row = CartSessionRow(id=cart.session_id, user_id=cart.user_id, merchant=cart.merchant, items=[])
            db.add(row)
        row.status = cart.status
        row.version = cart.version
        row.total = cart.total
        row.order_id = cart.order_id
        row.items.clear()
        await db.flush()  # delete old lines before re-inserting (unique sku per cart)
        for item in cart.items.values():
            row.items.append(
                CartItemRow(
                    sku=item.sku,
                    name=item.name,
                    quantity=Decimal(str(item.quantity)),
                    unit=item.unit,
                    unit_price=item.unit_price,
                    line_total=item.line_total,
                    estimated=item.estimated,
                )
            )
