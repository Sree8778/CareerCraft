from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from src.api.deps import Container, current_user_id, get_container

router = APIRouter(prefix="/api/v1/cart", tags=["cart"])


@router.get("/{session_id}")
async def get_cart(
    session_id: str,
    user_id: str = Depends(current_user_id),
    container: Container = Depends(get_container),
):
    cart = await container.cart_store.load(session_id)
    if cart is None or cart.user_id != user_id:
        raise HTTPException(404, "Cart not found")
    return cart.to_wire()
