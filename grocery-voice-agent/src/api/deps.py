from __future__ import annotations

from dataclasses import dataclass, field

import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from redis.asyncio import Redis

from src.core.config import Settings
from src.services.biometric import BiometricVerifier
from src.services.cart_service import CartService, CartStore
from src.services.checkout_service import CheckoutService
from src.services.merchants.base import BaseMerchantAdapter
from src.services.payments import PaymentGateway
from src.services.profiles import ProfileRepository


@dataclass
class Container:
    settings: Settings
    redis: Redis
    merchants: dict[str, BaseMerchantAdapter]
    payments: PaymentGateway
    profiles: ProfileRepository
    biometric_verifier: BiometricVerifier
    _closers: list = field(default_factory=list)

    @property
    def cart_store(self) -> CartStore:
        return CartStore(self.redis, self.settings.cart_ttl_seconds)

    def merchant(self, name: str) -> BaseMerchantAdapter:
        if name not in self.merchants:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"Unsupported merchant {name!r}")
        return self.merchants[name]

    def cart_service(self, merchant: str) -> CartService:
        return CartService(store=self.cart_store, merchant=self.merchant(merchant))

    def checkout_service(self, merchant: str) -> CheckoutService:
        return CheckoutService(
            cart_service=self.cart_service(merchant), merchant=self.merchant(merchant), payments=self.payments
        )


def get_container(request: Request) -> Container:
    return request.app.state.container


_bearer = HTTPBearer(auto_error=False)


async def current_user_id(
    creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
    container: Container = Depends(get_container),
) -> str:
    if creds is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Missing bearer token", headers={"WWW-Authenticate": "Bearer"})
    s = container.settings
    try:
        claims = jwt.decode(
            creds.credentials,
            s.jwt_secret,
            algorithms=["HS256"],
            audience=s.jwt_audience,
            options={"require": ["exp", "sub", "aud"]},
        )
    except jwt.PyJWTError:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid token", headers={"WWW-Authenticate": "Bearer"})
    return str(claims["sub"])
