from __future__ import annotations

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    environment: str = "dev"

    # App auth (JWTs minted by your identity provider / mobile login flow).
    jwt_secret: str = Field(default="change-me-change-me-change-me-32b")
    jwt_audience: str = "grocery-app"

    database_url: str = "postgresql+asyncpg://grocery:grocery@localhost:5432/grocery"
    redis_url: str = "redis://localhost:6379/0"
    cart_ttl_seconds: int = 60 * 60 * 6

    livekit_url: str = "ws://localhost:7880"
    livekit_api_key: str = "devkey"
    livekit_api_secret: str = "secret"
    livekit_token_ttl_seconds: int = 60 * 30
    agent_name: str = "grocery-assistant"

    deepgram_model: str = "nova-2"
    llm_model: str = "gpt-4.1-mini"
    cartesia_voice: str | None = None

    stripe_api_key: str | None = None
    stripe_webhook_secret: str | None = None

    # Shared secret for the dev/test device-assertion verifier. Replace the
    # verifier with WebAuthn before production (see services/biometric.py).
    device_assertion_secret: str | None = None

    default_merchant: str = "kroger"


@lru_cache
def get_settings() -> Settings:
    return Settings()
