# Grocery Voice Agent

Voice-guided US grocery ordering: the shopper talks to an agent in a LiveKit
WebRTC room while their phone shows the live cart, which is kept in sync over a
`cart_sync` data channel.

```
phone ──WebRTC audio──▶ LiveKit ──▶ voice_worker (livekit-agents)
  ▲                                   │ Silero VAD → Deepgram Nova-2 → OpenAI LLM (tools) → Cartesia TTS
  └──── data channel "cart_sync" ◀────┤
                                      ├─ GroceryToolkit ─▶ CartService (Redis) ─▶ Merchant adapter (Kroger / Instacart)
FastAPI ── token / cart / 1-tap checkout ┘                └▶ CheckoutService ─▶ Stripe
                                                              Postgres: user_profiles, preference_profiles, cart_sessions, cart_items
```

## Layout

| Path | What |
|---|---|
| `src/agent/voice_worker.py` | LiveKit job entrypoint, `GroceryAgent` with the 5 `@function_tool`s, VAD/STT/LLM/TTS session, data-channel listener |
| `src/agent/tools.py` | `GroceryToolkit`: tool logic, independent of LiveKit (used by both voice and touch events) |
| `src/agent/data_channel.py` | `cart_sync` emitter and client-event router |
| `src/agent/prompts.py` | System prompt (US units, organic vs conventional, store brands, "push options to the screen") |
| `src/core/units.py` | US unit vocabulary: gallons, quarts, fl oz vs oz, lbs, dozens, packages |
| `src/services/cart_service.py` | Redis cart with cross-process lock |
| `src/services/checkout_service.py` | Re-price → stock → slot → charge → order (refund on order failure) |
| `src/services/dietary.py` | Allergen + diet screening |
| `src/services/merchants/` | `BaseMerchantAdapter`, `MockKrogerAdapter`, `MockInstacartAdapter`, seed catalog |
| `src/api/` | FastAPI routers: auth, voice token, cart, checkout, Stripe webhook |
| `src/models/` | SQLAlchemy tables + Pydantic schemas |

## Run

```bash
uv sync
cp .env.example .env              # add DEEPGRAM / OPENAI / CARTESIA keys
docker compose up -d postgres redis livekit
uv run python -m src.core.init_db
uv run uvicorn --factory src.api.main:app_factory --reload
uv run python -m src.agent.voice_worker dev
```

Or everything in containers: `docker compose up --build`.

## Tests

```bash
uv run pytest                     # 141 tests; offline (fakeredis, SQLite, mocks)
docker compose up -d postgres redis
uv run pytest tests/integration   # real Postgres (pgvector) + Redis; auto-skipped if down
```

## Data channel protocol (`cart_sync`, reliable)

Agent → client:

```json
{"event": "CART_MUTATED", "action": "ADD|REMOVE|UPDATE", "item": {...}, "cart_total": 45.2,
 "session_id": "...", "cart_version": 7}
```

Other agent events: `CART_SNAPSHOT`, `SEARCH_RESULTS`, `SUBSTITUTIONS_OFFERED`,
`SAFETY_WARNING`, `CHECKOUT_PREVIEW`, `CHECKOUT_COMPLETED`, `ITEMS_UNAVAILABLE`, `ERROR`.

Client → agent: `CART_SYNC_REQUEST`, `CLIENT_REMOVE_ITEM {sku}`,
`CLIENT_SET_QUANTITY {sku, quantity}`, `CLIENT_ACCEPT_SUBSTITUTE {original_sku, substitute_sku}`.
Messages from anyone other than the shopper's identity are ignored.

`cart_version` is extra to the spec: clients use it to reconcile REST snapshots with live events.

## Design decisions

- **Allergen items are blocked**, not just warned, when added by voice. Diet
  conflicts (e.g. "not labeled vegan") warn but allow. Unlabelled data counts as a conflict.
- **Packages round up** ("half a gallon" of a 1-gal jug → 1 jug) and the agent says so.
  "oz" for a liquid means fluid ounces. Produce by count ("4 apples") is an estimated weight.
- **Quantity caps** (48 packages / 50 lb) guard against mis-heard numbers.
- **Checkout never charges a total the user didn't hear**: prices are re-checked
  first, and a change aborts with `price_changed`. Charges use Stripe idempotency
  keys, the cart is locked during payment, and a failed order is refunded.
- Money is `Decimal` end to end; floats only on the wire.

## Not production-ready yet

- **1-tap biometric checkout** uses an HMAC device-assertion stand-in
  (`services/biometric.py`). Replace it with WebAuthn/passkeys. In production
  it fails closed (`RejectAllVerifier`).
- **Merchants are mocks.** Real Kroger and Instacart clients need OAuth and their
  actual product, cart and order endpoints. The vendor-payload parsing paths already exist.
- **No sales tax** calculation; total = subtotal + delivery fee.
- **REST checkout doesn't notify a live room**: a 1-tap checkout during a
  voice session isn't pushed to the agent (it would need LiveKit `send_data` from the API).
- **No Alembic migrations** (`init_db` uses `create_all`). pgvector is enabled but unused.
- **The Stripe webhook** verifies signatures and logs, but doesn't yet update order state.
