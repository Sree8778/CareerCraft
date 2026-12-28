"""The bidirectional `cart_sync` data channel, without a real LiveKit room."""

import json

import pytest

from src.agent.data_channel import CART_SYNC_TOPIC, ClientEventRouter, DataChannelBridge


class FakePublisher:
    def __init__(self):
        self.sent: list[tuple[bytes, str, bool]] = []

    async def __call__(self, data: bytes, *, topic: str, reliable: bool) -> None:
        self.sent.append((data, topic, reliable))


async def test_emit_publishes_reliable_json_on_cart_sync():
    pub = FakePublisher()
    bridge = DataChannelBridge(pub)

    await bridge.emit({"event": "CART_MUTATED", "action": "ADD", "item": {}, "cart_total": 1.0})

    [(data, topic, reliable)] = pub.sent
    assert topic == CART_SYNC_TOPIC == "cart_sync"
    assert reliable is True
    assert json.loads(data)["event"] == "CART_MUTATED"


async def test_publish_failure_does_not_crash_the_agent():
    async def broken(data, *, topic, reliable):
        raise ConnectionError("room gone")

    await DataChannelBridge(broken).emit({"event": "X"})  # must not raise


@pytest.fixture
async def router(toolkit):
    return ClientEventRouter(toolkit)


async def test_client_can_remove_item_from_screen(router, toolkit, emitter):
    await toolkit.add_to_cart("EGGS-VITAL-PASTURE-12", 1, "dozen")

    await router.handle(json.dumps({"event": "CLIENT_REMOVE_ITEM", "sku": "EGGS-VITAL-PASTURE-12"}).encode())

    last = emitter.of("CART_MUTATED")[-1]
    assert last["action"] == "REMOVE"
    assert last["cart_total"] == 0.0


async def test_client_can_set_quantity(router, toolkit, emitter):
    await toolkit.add_to_cart("EGGS-VITAL-PASTURE-12", 1, "dozen")
    await router.handle(
        json.dumps({"event": "CLIENT_SET_QUANTITY", "sku": "EGGS-VITAL-PASTURE-12", "quantity": 3}).encode()
    )
    last = emitter.of("CART_MUTATED")[-1]
    assert last["action"] == "UPDATE"
    assert last["item"]["quantity"] == 3
    assert last["cart_total"] == pytest.approx(23.97)


async def test_client_accepts_substitute(router, toolkit, emitter):
    await toolkit.add_to_cart("EGGS-VITAL-PASTURE-12", 2, "dozen")
    await router.handle(
        json.dumps(
            {
                "event": "CLIENT_ACCEPT_SUBSTITUTE",
                "original_sku": "EGGS-VITAL-PASTURE-12",
                "substitute_sku": "EGGS-KROGER-LARGE-12",
            }
        ).encode()
    )
    actions = [(p["action"], p["item"]["sku"]) for p in emitter.of("CART_MUTATED")[-2:]]
    assert actions == [("REMOVE", "EGGS-VITAL-PASTURE-12"), ("ADD", "EGGS-KROGER-LARGE-12")]
    assert emitter.of("CART_MUTATED")[-1]["item"]["quantity"] == 2


async def test_sync_request_returns_snapshot(router, toolkit, emitter):
    await toolkit.add_to_cart("BREAD-LABREA-SOURDOUGH", 1, "loaf")
    await router.handle(b'{"event": "CART_SYNC_REQUEST"}')
    snap = emitter.of("CART_SNAPSHOT")[-1]
    assert snap["cart_total"] == pytest.approx(5.49)
    assert [i["sku"] for i in snap["items"]] == ["BREAD-LABREA-SOURDOUGH"]


@pytest.mark.parametrize("raw", [b"not json", b"[]", b'{"event": "HACK_THE_PLANET"}', b'{"no": "event"}'])
async def test_malformed_or_unknown_messages_are_ignored(router, emitter, raw):
    await router.handle(raw)
    assert emitter.of("CART_MUTATED") == []
    assert emitter.of("ERROR")  # client is told, agent keeps running
