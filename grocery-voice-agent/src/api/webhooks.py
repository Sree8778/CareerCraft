from __future__ import annotations

import logging

import stripe
from fastapi import APIRouter, Depends, Header, HTTPException, Request

from src.api.deps import Container, get_container

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/webhooks", tags=["webhooks"])


@router.post("/stripe")
async def stripe_webhook(
    request: Request,
    stripe_signature: str | None = Header(default=None, alias="Stripe-Signature"),
    container: Container = Depends(get_container),
):
    secret = container.settings.stripe_webhook_secret
    if not secret:
        raise HTTPException(503, "Stripe webhooks are not configured")
    payload = await request.body()
    try:
        event = stripe.Webhook.construct_event(payload, stripe_signature, secret)
    except (ValueError, stripe.SignatureVerificationError):
        raise HTTPException(400, "Invalid signature")

    if event.type == "payment_intent.payment_failed":
        logger.warning("payment failed for intent %s", getattr(event.data.object, "id", None))
    elif event.type == "payment_intent.succeeded":
        logger.info("payment succeeded for intent %s", getattr(event.data.object, "id", None))
    return {"received": True, "type": event.type}
