from __future__ import annotations

from typing import Protocol

from sqlalchemy.ext.asyncio import async_sessionmaker

from src.models.db import UserRow
from src.models.schemas import UserProfile


class ProfileRepository(Protocol):
    async def get(self, user_id: str) -> UserProfile | None: ...


class InMemoryProfileRepository:
    def __init__(self, profiles: list[UserProfile] | None = None) -> None:
        self._profiles = {p.user_id: p for p in profiles or []}

    async def get(self, user_id: str) -> UserProfile | None:
        return self._profiles.get(user_id)


class SqlProfileRepository:
    def __init__(self, sessionmaker: async_sessionmaker) -> None:
        self._sessionmaker = sessionmaker

    async def get(self, user_id: str) -> UserProfile | None:
        async with self._sessionmaker() as db:
            user = await db.get(UserRow, user_id)
            if user is None:
                return None
            prefs = user.preferences
            return UserProfile(
                user_id=user.id,
                display_name=user.display_name,
                zip_code=user.zip_code,
                stripe_customer_id=user.stripe_customer_id,
                default_payment_method_id=user.default_payment_method_id,
                dietary_flags=list(prefs.dietary_flags) if prefs else [],
                allergies=list(prefs.allergies) if prefs else [],
                brand_preferences=dict(prefs.brand_preferences) if prefs else {},
                prefers_organic=prefs.prefers_organic if prefs else False,
                prefers_store_brand=prefs.prefers_store_brand if prefs else False,
            )
