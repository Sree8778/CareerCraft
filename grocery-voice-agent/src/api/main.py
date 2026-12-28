from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from redis.asyncio import Redis

from src.api import auth, cart, checkout, voice, webhooks
from src.api.deps import Container
from src.core.config import Settings, get_settings
from src.core.database import create_engine, create_sessionmaker
from src.core.redis import create_redis
from src.services.biometric import BiometricVerifier, HmacDeviceAssertionVerifier, RejectAllVerifier
from src.services.merchants.base import BaseMerchantAdapter
from src.services.merchants.registry import MERCHANTS
from src.services.payments import PaymentGateway, build_payment_gateway
from src.services.profiles import ProfileRepository, SqlProfileRepository


def create_app(
    settings: Settings | None = None,
    *,
    redis: Redis | None = None,
    merchants: dict[str, BaseMerchantAdapter] | None = None,
    payments: PaymentGateway | None = None,
    profiles: ProfileRepository | None = None,
    biometric_verifier: BiometricVerifier | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    closers = []

    if redis is None:
        redis = create_redis(settings)
        closers.append(redis.aclose)
    if profiles is None:
        engine = create_engine(settings)
        profiles = SqlProfileRepository(create_sessionmaker(engine))
        closers.append(engine.dispose)
    if biometric_verifier is None:
        biometric_verifier = (
            HmacDeviceAssertionVerifier(settings.device_assertion_secret)
            if settings.device_assertion_secret and settings.environment != "production"
            else RejectAllVerifier()  # fail closed until WebAuthn is wired up
        )

    container = Container(
        settings=settings,
        redis=redis,
        merchants=merchants or {name: cls() for name, cls in MERCHANTS.items()},
        payments=payments or build_payment_gateway(settings),
        profiles=profiles,
        biometric_verifier=biometric_verifier,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        yield
        for close in closers:
            await close()

    app = FastAPI(title="Grocery Voice Assistant API", version="0.1.0", lifespan=lifespan)
    app.state.container = container
    for module in (auth, voice, cart, checkout, webhooks):
        app.include_router(module.router)

    @app.get("/healthz")
    async def healthz():
        return {"ok": True}

    return app


def app_factory() -> FastAPI:  # uvicorn --factory src.api.main:app_factory
    return create_app()
