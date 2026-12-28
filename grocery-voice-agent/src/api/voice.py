from __future__ import annotations

import json
import uuid
from datetime import timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from livekit import api
from pydantic import BaseModel

from src.api.deps import Container, current_user_id, get_container

router = APIRouter(prefix="/api/v1/voice", tags=["voice"])


class VoiceTokenRequest(BaseModel):
    session_id: str | None = None  # resume an existing cart session
    merchant: Literal["kroger", "instacart"] = "kroger"


class VoiceTokenResponse(BaseModel):
    token: str
    url: str
    room: str
    session_id: str


@router.post("/token", response_model=VoiceTokenResponse)
async def create_voice_token(
    body: VoiceTokenRequest,
    user_id: str = Depends(current_user_id),
    container: Container = Depends(get_container),
) -> VoiceTokenResponse:
    profile = await container.profiles.get(user_id)
    if profile is None:
        raise HTTPException(404, "Profile not found")

    merchant = body.merchant
    if body.session_id:
        cart = await container.cart_store.load(body.session_id)
        if cart is None or cart.user_id != user_id:
            raise HTTPException(404, "Session not found")  # don't reveal other users' sessions
        session_id, merchant = cart.session_id, cart.merchant
    else:
        session_id = uuid.uuid4().hex
        await container.cart_service(merchant).get_or_create(session_id, user_id=user_id)

    s = container.settings
    room = f"grocery-{session_id}"
    metadata = json.dumps({"user_id": user_id, "session_id": session_id, "merchant": merchant})
    token = (
        api.AccessToken(s.livekit_api_key, s.livekit_api_secret)
        .with_identity(user_id)
        .with_name(profile.display_name or user_id)
        .with_ttl(timedelta(seconds=s.livekit_token_ttl_seconds))
        .with_grants(
            api.VideoGrants(
                room_join=True, room=room, can_publish=True, can_subscribe=True, can_publish_data=True
            )
        )
        .with_room_config(
            api.RoomConfiguration(
                metadata=metadata,
                agents=[api.RoomAgentDispatch(agent_name=s.agent_name, metadata=metadata)],
            )
        )
        .to_jwt()
    )
    return VoiceTokenResponse(token=token, url=s.livekit_url, room=room, session_id=session_id)
