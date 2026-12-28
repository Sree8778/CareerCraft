"""Bidirectional WebRTC data channel (`cart_sync` topic).

Agent -> client events: CART_MUTATED, CART_SNAPSHOT, SEARCH_RESULTS,
SUBSTITUTIONS_OFFERED, SAFETY_WARNING, CHECKOUT_PREVIEW, CHECKOUT_COMPLETED,
ITEMS_UNAVAILABLE, ERROR.

Client -> agent events: CART_SYNC_REQUEST, CLIENT_REMOVE_ITEM,
CLIENT_SET_QUANTITY, CLIENT_ACCEPT_SUBSTITUTE.
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Protocol

if TYPE_CHECKING:
    from src.agent.tools import GroceryToolkit

logger = logging.getLogger(__name__)

CART_SYNC_TOPIC = "cart_sync"
MAX_INBOUND_BYTES = 16 * 1024


class Emitter(Protocol):
    async def emit(self, payload: dict[str, Any]) -> None: ...


Publisher = Callable[..., Awaitable[None]]  # (data: bytes, *, topic: str, reliable: bool)


class DataChannelBridge:
    def __init__(self, publish: Publisher, topic: str = CART_SYNC_TOPIC) -> None:
        self._publish = publish
        self.topic = topic

    async def emit(self, payload: dict[str, Any]) -> None:
        data = json.dumps(payload, separators=(",", ":")).encode()
        try:
            await self._publish(data, topic=self.topic, reliable=True)
        except Exception:  # never let a UI sync failure kill the voice turn
            logger.exception("failed to publish %s on %s", payload.get("event"), self.topic)


class ClientEventRouter:
    """Applies touch-screen actions sent from the client over the data channel."""

    def __init__(self, toolkit: GroceryToolkit) -> None:
        self.toolkit = toolkit
        self._handlers: dict[str, Callable[[dict[str, Any]], Awaitable[Any]]] = {
            "CART_SYNC_REQUEST": lambda m: toolkit.cart_snapshot(),
            "CLIENT_REMOVE_ITEM": lambda m: toolkit.remove_from_cart(str(m["sku"])),
            "CLIENT_SET_QUANTITY": lambda m: toolkit.set_quantity(str(m["sku"]), float(m["quantity"])),
            "CLIENT_ACCEPT_SUBSTITUTE": lambda m: toolkit.accept_substitute(
                str(m["original_sku"]), str(m["substitute_sku"])
            ),
        }

    async def _error(self, code: str, message: str) -> None:
        await self.toolkit.emitter.emit({"event": "ERROR", "code": code, "message": message})

    async def handle(self, data: bytes) -> None:
        if len(data) > MAX_INBOUND_BYTES:
            return await self._error("PAYLOAD_TOO_LARGE", "Message too large.")
        try:
            message = json.loads(data)
        except (ValueError, UnicodeDecodeError):
            return await self._error("BAD_JSON", "Could not parse message.")
        if not isinstance(message, dict) or not isinstance(message.get("event"), str):
            return await self._error("BAD_MESSAGE", "Message must be an object with an 'event'.")
        handler = self._handlers.get(message["event"])
        if handler is None:
            return await self._error("UNKNOWN_EVENT", f"Unsupported event {message['event']!r}.")
        try:
            await handler(message)
        except (KeyError, TypeError, ValueError) as exc:
            await self._error("BAD_MESSAGE", f"Invalid fields: {exc}")
