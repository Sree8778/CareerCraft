from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from src.api.deps import Container, current_user_id, get_container

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


@router.get("/me")
async def me(user_id: str = Depends(current_user_id), container: Container = Depends(get_container)):
    profile = await container.profiles.get(user_id)
    if profile is None:
        raise HTTPException(404, "Profile not found")
    return profile.model_dump(
        include={"user_id", "display_name", "zip_code", "dietary_flags", "allergies", "brand_preferences",
                 "prefers_organic", "prefers_store_brand"}
    ) | {"has_payment_method": bool(profile.default_payment_method_id)}
