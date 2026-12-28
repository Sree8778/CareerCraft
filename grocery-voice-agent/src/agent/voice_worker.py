"""LiveKit Agents worker: one job per grocery voice room.

Pipeline: Silero VAD -> Deepgram Nova-2 (streaming STT) -> OpenAI function-
calling LLM -> Cartesia streaming TTS, with VAD-driven barge-in so the user
can cut the agent off mid-sentence.

Run:  python -m src.agent.voice_worker dev
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from typing import Any

from livekit import rtc
from livekit.agents import (
    Agent,
    AgentSession,
    AutoSubscribe,
    JobContext,
    JobProcess,
    RunContext,
    WorkerOptions,
    cli,
    function_tool,
)
from livekit.plugins import cartesia, deepgram, openai, silero

from src.agent.data_channel import CART_SYNC_TOPIC, ClientEventRouter, DataChannelBridge
from src.agent.prompts import build_instructions
from src.agent.tools import GroceryToolkit
from src.core.config import Settings, get_settings
from src.core.database import create_engine, create_sessionmaker
from src.core.redis import create_redis
from src.services.cart_service import CartService, CartStore
from src.services.checkout_service import CheckoutService
from src.services.merchants.registry import build_merchant
from src.services.payments import build_payment_gateway
from src.services.persistence import persist_cart_snapshot
from src.services.profiles import SqlProfileRepository

logger = logging.getLogger("grocery-agent")

# Domain words Nova-2 tends to mis-hear; boosted via Deepgram keywords.
STT_KEYWORDS = [
    ("Honeycrisp", 2.0), ("Chobani", 2.0), ("sourdough", 1.5), ("pasture-raised", 1.5),
    ("Kroger", 1.5), ("Simple Truth", 1.5), ("Vital Farms", 1.5), ("organic", 1.0),
]


@dataclass(frozen=True)
class RoomMetadata:
    user_id: str
    session_id: str
    merchant: str

    @classmethod
    def parse(cls, *candidates: str | None, default_merchant: str) -> RoomMetadata:
        for raw in candidates:
            if not raw:
                continue
            try:
                data = json.loads(raw)
            except ValueError:
                continue
            if isinstance(data, dict) and data.get("user_id") and data.get("session_id"):
                return cls(str(data["user_id"]), str(data["session_id"]), str(data.get("merchant") or default_merchant))
        raise ValueError("room metadata must contain user_id and session_id")


class GroceryAgent(Agent):
    """Binds the toolkit as LLM function tools. Tool results are compacted so
    the LLM context stays small; the full lists go to the screen."""

    def __init__(self, toolkit: GroceryToolkit, instructions: str) -> None:
        super().__init__(instructions=instructions)
        self.toolkit = toolkit

    @staticmethod
    def _compact(result: dict[str, Any], keep_results: int = 6) -> dict[str, Any]:
        out = dict(result)
        if "results" in out:
            out["results"] = [
                {k: r[k] for k in ("sku", "name", "brand", "price", "size", "organic", "allergen_conflict", "warnings")}
                for r in out["results"][:keep_results]
            ]
        return out

    @function_tool()
    async def search_catalog(
        self,
        context: RunContext,
        query: str,
        brand_preference: str | None = None,
        organic_only: bool = False,
    ) -> dict[str, Any]:
        """Search the store catalog. Results are shown on the user's screen.

        Args:
            query: What the user asked for, e.g. "whole milk" or "sourdough bread".
            brand_preference: A brand the user asked for, e.g. "Horizon" or "store brand".
            organic_only: True only if the user explicitly wants organic.
        """
        return self._compact(await self.toolkit.search_catalog(query, brand_preference, organic_only))

    @function_tool()
    async def add_to_cart(self, context: RunContext, sku: str, quantity: float, unit: str) -> dict[str, Any]:
        """Add an item to the cart using a SKU returned by search_catalog.

        Args:
            sku: The product SKU from search results.
            quantity: The number the user said, e.g. 2 or 1.5.
            unit: The unit the user said, e.g. "gallons", "lbs", "oz", "dozen", "each".
        """
        return await self.toolkit.add_to_cart(sku, quantity, unit)

    @function_tool()
    async def remove_from_cart(self, context: RunContext, sku: str) -> dict[str, Any]:
        """Remove an item from the cart entirely.

        Args:
            sku: The SKU of the cart item to remove.
        """
        return await self.toolkit.remove_from_cart(sku)

    @function_tool()
    async def request_substitutions(self, context: RunContext, sku: str) -> dict[str, Any]:
        """Find the top two alternatives for an item (e.g. when out of stock) and show them on screen.

        Args:
            sku: The SKU that needs a substitute.
        """
        return await self.toolkit.request_substitutions(sku)

    @function_tool()
    async def checkout_cart(self, context: RunContext, confirm: bool) -> dict[str, Any]:
        """Check out. Call with confirm=false to get the total and delivery window,
        then with confirm=true ONLY after the user explicitly agrees.

        Args:
            confirm: False to preview, True to charge the saved card and place the order.
        """
        return await self.toolkit.checkout_cart(confirm)


def prewarm(proc: JobProcess) -> None:
    # Aggressive barge-in: short min speech + short silence so the user can cut in fast.
    proc.userdata["vad"] = silero.VAD.load(
        min_speech_duration=0.05,
        min_silence_duration=0.3,
        activation_threshold=0.45,
    )


def build_session(settings: Settings, vad: Any) -> AgentSession:
    return AgentSession(
        vad=vad,
        stt=deepgram.STT(
            model=settings.deepgram_model,  # nova-2
            language="en-US",
            interim_results=True,
            smart_format=True,
            numerals=True,
            keywords=STT_KEYWORDS,
        ),
        llm=openai.LLM(model=settings.llm_model, temperature=0.3, parallel_tool_calls=False),
        tts=cartesia.TTS(**({"voice": settings.cartesia_voice} if settings.cartesia_voice else {})),
        turn_handling={
            "interruption": {
                "enabled": True,
                "mode": "vad",
                "min_duration": 0.2,  # aggressive: 200 ms of speech interrupts TTS
                "min_words": 0,
                "resume_false_interruption": True,
                "false_interruption_timeout": 1.0,
            },
            "endpointing": {"min_delay": 0.4, "max_delay": 2.5},
        },
    )


async def entrypoint(ctx: JobContext) -> None:
    settings = get_settings()
    await ctx.connect(auto_subscribe=AutoSubscribe.AUDIO_ONLY)

    meta = RoomMetadata.parse(ctx.room.metadata, ctx.job.metadata, default_merchant=settings.default_merchant)
    ctx.log_context_fields = {"session_id": meta.session_id, "user_id": meta.user_id}

    redis = create_redis(settings)
    engine = create_engine(settings)
    sessionmaker = create_sessionmaker(engine)

    profile = await SqlProfileRepository(sessionmaker).get(meta.user_id)
    if profile is None:
        logger.error("no profile for user %s; ending job", meta.user_id)
        ctx.shutdown(reason="unknown user")
        return

    merchant = build_merchant(meta.merchant)
    carts = CartService(store=CartStore(redis, settings.cart_ttl_seconds), merchant=merchant)
    await carts.get_or_create(meta.session_id, user_id=profile.user_id)

    async def publish(data: bytes, *, topic: str, reliable: bool) -> None:
        await ctx.room.local_participant.publish_data(data, topic=topic, reliable=reliable)

    bridge = DataChannelBridge(publish)
    toolkit = GroceryToolkit(
        session_id=meta.session_id,
        profile=profile,
        cart_service=carts,
        merchant=merchant,
        checkout_service=CheckoutService(
            cart_service=carts, merchant=merchant, payments=build_payment_gateway(settings)
        ),
        emitter=bridge,
    )
    router = ClientEventRouter(toolkit)
    pending: set[asyncio.Task] = set()

    @ctx.room.on("data_received")
    def _on_data(packet: rtc.DataPacket) -> None:
        # Only the shopper may drive the cart from the screen.
        if packet.topic != CART_SYNC_TOPIC or packet.participant is None:
            return
        if packet.participant.identity != meta.user_id:
            logger.warning("ignoring cart_sync data from %s", packet.participant.identity)
            return
        task = asyncio.create_task(router.handle(packet.data))
        pending.add(task)
        task.add_done_callback(pending.discard)

    async def _on_shutdown(reason: str = "") -> None:
        try:
            cart = await carts.get(meta.session_id)
            if cart is not None:
                await persist_cart_snapshot(sessionmaker, cart)
        except Exception:
            logger.exception("failed to persist cart snapshot")
        finally:
            await redis.aclose()
            await engine.dispose()

    ctx.add_shutdown_callback(_on_shutdown)

    session = build_session(settings, ctx.proc.userdata["vad"])
    await session.start(agent=GroceryAgent(toolkit, build_instructions(profile)), room=ctx.room)
    await toolkit.cart_snapshot()  # hydrate the client's cart view on join
    await session.generate_reply(instructions="Greet the user by first name in one short sentence and ask what they need.")


def main() -> None:
    settings = get_settings()
    cli.run_app(WorkerOptions(entrypoint_fnc=entrypoint, prewarm_fnc=prewarm, agent_name=settings.agent_name))


if __name__ == "__main__":
    main()
