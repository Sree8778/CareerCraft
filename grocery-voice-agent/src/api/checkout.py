from __future__ import annotations

from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from src.api.deps import Container, current_user_id, get_container
from src.models.schemas import to_money

router = APIRouter(prefix="/api/v1/checkout", tags=["checkout"])


class ConfirmRequest(BaseModel):
    session_id: str
    expected_total: Decimal = Field(gt=0, description="The total the user saw and approved")
    device_assertion: str = Field(min_length=1, max_length=4096)


_STATUS = {
    "completed": 200,
    "needs_confirmation": 409,
    "price_changed": 409,
    "out_of_stock": 409,
    "in_progress": 409,
}
_ERRORS = {
    "TOTAL_MISMATCH": 409,
    "EMPTY_CART": 400,
    "NO_PAYMENT_METHOD": 400,
    "NO_DELIVERY_SLOTS": 409,
    "PAYMENT_FAILED": 402,
    "ORDER_FAILED": 502,
    "CART_NOT_FOUND": 404,
}


@router.post("/confirm")
async def confirm_checkout(
    body: ConfirmRequest,
    user_id: str = Depends(current_user_id),
    container: Container = Depends(get_container),
):
    """Fallback 1-tap checkout after on-device biometric approval."""
    cart = await container.cart_store.load(body.session_id)
    if cart is None or cart.user_id != user_id:
        raise HTTPException(404, "Cart not found")

    expected = to_money(body.expected_total)
    verified = await container.biometric_verifier.verify(
        user_id=user_id, session_id=body.session_id, amount_cents=int(expected * 100), assertion=body.device_assertion
    )
    if not verified:
        raise HTTPException(401, "Biometric verification failed")

    profile = await container.profiles.get(user_id)
    if profile is None:
        raise HTTPException(404, "Profile not found")

    outcome = await container.checkout_service(cart.merchant).checkout(
        body.session_id, profile, confirm=True, expected_total=expected
    )
    code = _ERRORS.get(outcome.error, 400) if outcome.status == "error" else _STATUS.get(outcome.status, 409)
    return JSONResponse(status_code=code, content=outcome.to_dict())
