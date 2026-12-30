"""Web Push (VAPID) notification service connected to EventBus hooks."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
from pathlib import Path
from typing import Any, Callable

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from app.config import Settings
from app.db import Database
from app.models import StoredEvent

logger = logging.getLogger(__name__)

PushSender = Callable[[dict[str, Any], str, str, dict[str, str]], None]


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _default_webpush_sender(
    subscription_info: dict[str, Any],
    payload_str: str,
    private_key_path: str,
    vapid_claims: dict[str, str],
) -> None:
    from pywebpush import webpush

    webpush(
        subscription_info=subscription_info,
        data=payload_str,
        vapid_private_key=private_key_path,
        vapid_claims=vapid_claims,
        timeout=10,
    )


def _generate_vapid_keypair(private_pem_path: Path, keys_json_path: Path) -> tuple[str, str]:
    private_key = ec.generate_private_key(ec.SECP256R1())
    pem_bytes = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_bytes = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.X962,
        format=serialization.PublicFormat.UncompressedPoint,
    )
    public_b64 = _b64url_encode(public_bytes)

    private_pem_path.parent.mkdir(parents=True, exist_ok=True)
    private_pem_path.write_bytes(pem_bytes)
    try:
        os.chmod(private_pem_path, 0o600)
    except OSError:
        pass

    keys_json_path.write_text(
        json.dumps({"public_key": public_b64}, indent=2),
        encoding="utf-8",
    )
    return public_b64, str(private_pem_path)


def _notification_from_event(event: StoredEvent) -> tuple[str, str, str, dict[str, Any]] | None:
    p = event.payload
    sid = event.session_id

    if event.type == "state_changed":
        state = str(p.get("state", ""))
        if state == "WAITING_PLAN_APPROVAL":
            return (
                "LocalPilot: 計画承認待ち",
                "implementation_plan.md が作成されました。内容を確認・承認してください。",
                f"lp-plan-{sid}",
                {"session_id": sid, "tab": "plan"},
            )
        if state == "COMPLETED":
            return (
                "LocalPilot: タスク完了",
                "エージェントの実行が完了しました。",
                f"lp-done-{sid}",
                {"session_id": sid, "tab": "chat"},
            )
        if state == "ERROR":
            err = str(p.get("error_message") or "実行中にエラーが発生しました。").strip()
            return (
                "LocalPilot: エラー発生",
                err[:140],
                f"lp-err-{sid}",
                {"session_id": sid, "tab": "chat"},
            )

    if event.type == "approval_requested":
        approval = p.get("approval") if isinstance(p.get("approval"), dict) else {}
        tool_name = str(approval.get("tool_name", "tool"))
        preview = approval.get("preview") if isinstance(approval.get("preview"), dict) else {}
        if tool_name == "edit_file":
            detail = f"ファイル編集: {preview.get('path', '')}"
        elif tool_name == "run_command":
            cmd = str(preview.get("command", "")).strip().replace("\n", " ")
            detail = f"コマンド実行: {cmd[:100]}"
        else:
            detail = f"ツール承認: {tool_name}"
        return (
            "LocalPilot: ツール承認待ち",
            detail,
            f"lp-approval-{sid}",
            {"session_id": sid, "tab": "chat"},
        )

    return None


class PushNotificationService:
    """Manages VAPID keys, subscription dispatch, and EventBus notification hooks."""

    def __init__(
        self,
        db: Database,
        settings: Settings,
        *,
        sender: PushSender | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self._sender: PushSender = sender or _default_webpush_sender
        self.enabled: bool = bool(settings.push_enabled)
        self.vapid_public_key: str = ""
        self._vapid_private_key_path: str = ""

    def initialize(self) -> None:
        if not self.enabled:
            return

        data_dir = self.settings.data_dir_path
        data_dir.mkdir(parents=True, exist_ok=True)
        pem_path = data_dir / "vapid_private.pem"
        json_path = data_dir / "vapid_keys.json"

        env_pub = self.settings.vapid_public_key.strip()
        env_priv = self.settings.vapid_private_key.strip()
        if env_pub and env_priv:
            self.vapid_public_key = env_pub
            if "BEGIN " in env_priv:
                pem_path.write_text(env_priv, encoding="utf-8")
                try:
                    os.chmod(pem_path, 0o600)
                except OSError:
                    pass
                self._vapid_private_key_path = str(pem_path)
            else:
                self._vapid_private_key_path = env_priv
            return

        if pem_path.is_file() and json_path.is_file():
            try:
                saved = json.loads(json_path.read_text(encoding="utf-8"))
                pub = str(saved.get("public_key", "")).strip()
                if pub:
                    self.vapid_public_key = pub
                    self._vapid_private_key_path = str(pem_path)
                    return
            except Exception as exc:
                logger.warning("Failed to reload VAPID keys (%s); regenerating", exc)

        pub, priv_path = _generate_vapid_keypair(pem_path, json_path)
        self.vapid_public_key = pub
        self._vapid_private_key_path = priv_path

    async def send_notification(
        self,
        title: str,
        body: str,
        *,
        tag: str = "localpilot",
        data: dict[str, Any] | None = None,
    ) -> dict[str, int]:
        if not self.enabled or not self._vapid_private_key_path:
            return {"sent": 0, "failed": 0, "removed": 0}

        subs = await self.db.list_push_subscriptions()
        if not subs:
            return {"sent": 0, "failed": 0, "removed": 0}

        payload_str = json.dumps(
            {
                "title": title,
                "body": body,
                "tag": tag,
                "data": data or {},
            },
            ensure_ascii=False,
        )
        claims = {"sub": self.settings.vapid_subject}

        sent = 0
        failed = 0
        removed = 0

        for sub in subs:
            sub_info = {
                "endpoint": sub.endpoint,
                "keys": {"p256dh": sub.p256dh, "auth": sub.auth},
            }
            try:
                await asyncio.to_thread(
                    self._sender,
                    sub_info,
                    payload_str,
                    self._vapid_private_key_path,
                    claims,
                )
                sent += 1
            except Exception as exc:
                status_code = None
                resp = getattr(exc, "response", None)
                if resp is not None:
                    status_code = getattr(resp, "status_code", None)
                if status_code in (404, 410):
                    await self.db.delete_push_subscription(sub.endpoint)
                    removed += 1
                else:
                    logger.warning("Web Push send failed for %s: %s", sub.id, exc)
                    failed += 1

        return {"sent": sent, "failed": failed, "removed": removed}

    async def handle_event(self, event: StoredEvent) -> None:
        """EventBus hook dispatching Push alerts for key session milestones."""
        if not self.enabled:
            return
        spec = _notification_from_event(event)
        if spec is None:
            return
        title, body, tag, data = spec
        await self.send_notification(title, body, tag=tag, data=data)
