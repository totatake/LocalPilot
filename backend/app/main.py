"""FastAPI application factory and single-port static SPA / PWA entrypoint."""

from __future__ import annotations

from contextlib import asynccontextmanager
import ipaddress
import json
from pathlib import Path
from typing import AsyncIterator

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.agent.session_manager import SessionManager
from app.config import Settings
from app.db import Database
from app.event_bus import EventBus
from app.llm_client import LLMClientProtocol, OpenAICompatibleLLMClient
from app.preview_detector import PreviewProcessManager
from app.push_service import PushNotificationService, PushSender
from app.routers import projects, push, sessions, workspace

_TAILSCALE_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")


def _extract_request_host(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-host", "")
    raw = forwarded.split(",", 1)[0].strip() if forwarded.strip() else request.headers.get("host", "").strip()
    if not raw:
        return ""
    if raw.startswith("["):
        end_idx = raw.find("]")
        host = raw[1:end_idx] if end_idx != -1 else raw[1:]
    elif raw.count(":") == 1:
        host = raw.split(":", 1)[0]
    else:
        host = raw
    return host.strip().lower().rstrip(".")


def _classify_pwa_origin(request: Request, cfg: Settings) -> str:
    if request.headers.get("tailscale-user-login", "").strip():
        return "tailscale"

    host = _extract_request_host(request)
    if not host:
        return "default"

    configured_ts = cfg.tailscale_host.strip().lower().split(":", 1)[0].rstrip(".")
    if host.endswith(".ts.net") or (configured_ts and host == configured_ts):
        return "tailscale"

    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        if host.endswith((".local", ".lan", ".home.arpa")):
            return "lan"
        return "default"

    if isinstance(ip, ipaddress.IPv4Address) and ip in _TAILSCALE_CGNAT_NET:
        return "tailscale"
    if not ip.is_loopback and (ip.is_private or ip.is_link_local):
        return "lan"
    return "default"


def _build_manifest_bytes(
    manifest_path: Path,
    dist_dir: Path,
    request: Request,
    cfg: Settings,
) -> bytes:
    try:
        parsed = json.loads(manifest_path.read_text(encoding="utf-8"))
        data = parsed if isinstance(parsed, dict) else {}
    except (OSError, json.JSONDecodeError):
        data = {}

    origin_kind = _classify_pwa_origin(request, cfg)
    fallback_name = cfg.pwa_name.strip() or "LocalPilot"
    if origin_kind == "tailscale":
        app_name = cfg.pwa_name_tailscale.strip() or fallback_name
    elif origin_kind == "lan":
        app_name = cfg.pwa_name_lan.strip() or fallback_name
    else:
        app_name = fallback_name

    data["name"] = app_name
    data["short_name"] = app_name

    icons_dir = dist_dir / "icons"
    if (
        origin_kind == "lan"
        and (icons_dir / "icon-lan-192.png").is_file()
        and (icons_dir / "icon-lan-512.png").is_file()
    ):
        lan_icons = [
            {
                "src": "/icons/icon-lan-192.png",
                "sizes": "192x192",
                "type": "image/png",
                "purpose": "any",
            },
            {
                "src": "/icons/icon-lan-512.png",
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "any",
            },
        ]
        if (icons_dir / "icon-lan-maskable-512.png").is_file():
            lan_icons.append(
                {
                    "src": "/icons/icon-lan-maskable-512.png",
                    "sizes": "512x512",
                    "type": "image/png",
                    "purpose": "maskable",
                }
            )
        data["icons"] = lan_icons

    return json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")


def create_app(
    settings: Settings | None = None,
    llm_client: LLMClientProtocol | None = None,
    push_sender: PushSender | None = None,
) -> FastAPI:
    cfg = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        cfg.data_dir_path.mkdir(parents=True, exist_ok=True)
        db = Database(cfg.database_file_path)
        await db.connect()
        if cfg.has_target_project_dir:
            await db.ensure_default_project(cfg.target_project_path)

        event_bus = EventBus(db)
        push_service = PushNotificationService(db, cfg, sender=push_sender)
        push_service.initialize()
        event_bus.register_hook(push_service.handle_event)

        preview_manager = PreviewProcessManager()
        client = llm_client or OpenAICompatibleLLMClient(cfg)
        session_manager = SessionManager(
            db, event_bus, cfg, client, preview_manager=preview_manager
        )

        app.state.settings = cfg
        app.state.db = db
        app.state.event_bus = event_bus
        app.state.push_service = push_service
        app.state.preview_manager = preview_manager
        app.state.session_manager = session_manager
        app.state.agent_manager = session_manager

        await session_manager.recover_on_startup()
        try:
            yield
        finally:
            await session_manager.shutdown()
            await db.close()

    app = FastAPI(title="LocalPilot", version="0.3.0", lifespan=lifespan)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origin_list,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["Last-Event-ID"],
    )

    app.include_router(projects.router)
    app.include_router(push.router)
    app.include_router(sessions.router)
    app.include_router(workspace.router)

    # Serve built frontend/dist for single-port self-hosting & PWA on LAN / Tailscale
    dist_dir = Path(cfg.frontend_dist_dir).expanduser().resolve()
    if dist_dir.is_dir() and (dist_dir / "index.html").is_file():
        assets_dir = dist_dir / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @app.api_route("/{full_path:path}", methods=["GET", "HEAD"], include_in_schema=False)
        async def serve_spa(full_path: str, request: Request) -> Response:
            if full_path.startswith("api/"):
                raise HTTPException(status_code=404, detail="API endpoint not found.")
            candidate = (dist_dir / full_path).resolve()
            if (
                full_path
                and candidate.is_relative_to(dist_dir)
                and candidate.is_file()
            ):
                if full_path == "manifest.webmanifest":
                    payload = _build_manifest_bytes(candidate, dist_dir, request, cfg)
                    headers = {
                        "Cache-Control": "no-cache",
                        "Vary": "Host, X-Forwarded-Host",
                    }
                    if request.method == "HEAD":
                        return Response(
                            status_code=200,
                            media_type="application/manifest+json",
                            headers={**headers, "Content-Length": str(len(payload))},
                        )
                    return Response(
                        content=payload,
                        status_code=200,
                        media_type="application/manifest+json",
                        headers=headers,
                    )
                if full_path == "sw.js":
                    return FileResponse(
                        str(candidate),
                        media_type="application/javascript",
                        headers={
                            "Cache-Control": "no-cache",
                            "Service-Worker-Allowed": "/",
                        },
                    )
                return FileResponse(str(candidate))
            return FileResponse(str(dist_dir / "index.html"))

    return app


app = create_app()
