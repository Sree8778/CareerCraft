"""Step-up verification for 1-tap checkout.

The phone performs Face ID / fingerprint locally and unlocks a device-bound
key, which signs `user_id:session_id:amount_cents`. Binding the amount means
a captured assertion can't be replayed for a different total.

`HmacDeviceAssertionVerifier` is a symmetric stand-in for development and
tests. In production replace it with a WebAuthn/passkey verifier (asymmetric
device key, server-issued challenge containing the amount).
"""

from __future__ import annotations

import hashlib
import hmac
from typing import Protocol


class BiometricVerifier(Protocol):
    async def verify(self, *, user_id: str, session_id: str, amount_cents: int, assertion: str) -> bool: ...


class HmacDeviceAssertionVerifier:
    def __init__(self, secret: str) -> None:
        if not secret:
            raise ValueError("device assertion secret is required")
        self._secret = secret.encode()

    async def verify(self, *, user_id: str, session_id: str, amount_cents: int, assertion: str) -> bool:
        msg = f"{user_id}:{session_id}:{amount_cents}".encode()
        expected = hmac.new(self._secret, msg, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, assertion or "")


class RejectAllVerifier:
    """Default when nothing is configured: fail closed."""

    async def verify(self, **_) -> bool:
        return False
