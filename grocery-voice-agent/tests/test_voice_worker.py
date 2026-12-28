"""Smoke tests for the LiveKit binding (no network, no real room)."""

import json

import pytest

from src.agent.prompts import build_instructions
from src.agent.voice_worker import GroceryAgent, RoomMetadata, build_session
from src.core.config import Settings

EXPECTED_TOOLS = {"search_catalog", "add_to_cart", "remove_from_cart", "request_substitutions", "checkout_cart"}


async def test_agent_exposes_exactly_the_five_tools(toolkit, profile):
    agent = GroceryAgent(toolkit, build_instructions(profile))
    names = {t.info.name for t in agent.tools}
    assert names == EXPECTED_TOOLS


async def test_tool_schemas_match_spec(toolkit, profile):
    from livekit.agents.llm.utils import build_legacy_openai_schema

    agent = GroceryAgent(toolkit, build_instructions(profile))
    schemas = {t.info.name: build_legacy_openai_schema(t)["function"]["parameters"] for t in agent.tools}
    assert set(schemas["search_catalog"]["properties"]) == {"query", "brand_preference", "organic_only"}
    assert schemas["search_catalog"]["required"] == ["query"]
    assert set(schemas["add_to_cart"]["properties"]) == {"sku", "quantity", "unit"}
    assert schemas["add_to_cart"]["properties"]["quantity"]["type"] == "number"
    assert schemas["checkout_cart"]["properties"]["confirm"]["type"] == "boolean"


async def test_bound_tool_delegates_to_toolkit(toolkit, profile, emitter):
    agent = GroceryAgent(toolkit, build_instructions(profile))
    result = await agent.add_to_cart(None, "BREAD-LABREA-SOURDOUGH", 1, "loaf")
    assert result["status"] == "ok"
    assert emitter.of("CART_MUTATED")


async def test_search_result_is_compacted_for_llm(toolkit, profile):
    agent = GroceryAgent(toolkit, build_instructions(profile))
    result = await agent.search_catalog(None, "milk")
    assert len(result["results"]) <= 6
    assert set(result["results"][0]) == {"sku", "name", "brand", "price", "size", "organic", "allergen_conflict", "warnings"}


def test_instructions_carry_allergies_and_screen_rule(peanut_profile):
    text = build_instructions(peanut_profile)
    assert "peanuts" in text and "ALLERGIES" in text
    assert "NEVER recite a long menu" in text


def test_room_metadata_parsing():
    meta = RoomMetadata.parse(
        "", json.dumps({"user_id": "u1", "session_id": "s1", "merchant": "instacart"}), default_merchant="kroger"
    )
    assert meta == RoomMetadata("u1", "s1", "instacart")
    with pytest.raises(ValueError):
        RoomMetadata.parse("{}", None, default_merchant="kroger")


async def test_session_pipeline_builds(monkeypatch):
    for var in ("DEEPGRAM_API_KEY", "OPENAI_API_KEY", "CARTESIA_API_KEY"):
        monkeypatch.setenv(var, "test")
    session = build_session(Settings(), vad=None)
    assert type(session.stt).__module__.startswith("livekit.plugins.deepgram")
    assert type(session.llm).__module__.startswith("livekit.plugins.openai")
    assert type(session.tts).__module__.startswith("livekit.plugins.cartesia")
