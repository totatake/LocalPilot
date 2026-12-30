"""Web Push configuration, subscription, and test notification endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Request, status

from app.db import Database
from app.models import (
    PushConfigResponse,
    PushSubscribeRequest,
    PushSubscriptionRecord,
    PushUnsubscribeRequest,
)
from app.push_service import PushNotificationService

router = APIRouter(prefix="/api/push", tags=["push"])


def _get_deps(request: Request) -> tuple[Database, PushNotificationService]:
    return request.app.state.db, request.app.state.push_service


@router.get("/config", response_model=PushConfigResponse)
async def get_push_config(request: Request) -> PushConfigResponse:
    db, push_service = _get_deps(request)
    subs = await db.list_push_subscriptions()
    return PushConfigResponse(
        enabled=push_service.enabled,
        vapid_public_key=push_service.vapid_public_key if push_service.enabled else "",
        subscription_count=len(subs),
    )


@router.post(
    "/subscribe",
    response_model=PushSubscriptionRecord,
    status_code=status.HTTP_201_CREATED,
)
async def subscribe_push(
    request: Request, body: PushSubscribeRequest
) -> PushSubscriptionRecord:
    db, _ = _get_deps(request)
    ua = body.user_agent or request.headers.get("User-Agent", "")
    return await db.upsert_push_subscription(
        endpoint=body.endpoint,
        p256dh=body.keys.p256dh,
        auth=body.keys.auth,
        user_agent=ua[:500],
    )


@router.post("/unsubscribe")
async def unsubscribe_push(request: Request, body: PushUnsubscribeRequest) -> dict:
    db, _ = _get_deps(request)
    deleted = await db.delete_push_subscription(body.endpoint)
    return {"deleted": deleted}


@router.post("/test")
async def send_test_push(request: Request) -> dict:
    _, push_service = _get_deps(request)
    return await push_service.send_notification(
        "LocalPilot: テスト通知",
        "Web Push 通知は正常に動作しています。",
        tag="lp-test",
        data={"tab": "chat"},
    )
