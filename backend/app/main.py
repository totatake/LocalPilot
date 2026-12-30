"""FastAPI application factory and single-port static SPA / PWA entrypoint."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

from fastapi import FastAPI, HTTPException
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
        async def serve_spa(full_path: str) -> FileResponse:
            if full_path.startswith("api/"):
                raise HTTPException(status_code=404, detail="API endpoint not found.")
            candidate = (dist_dir / full_path).resolve()
            if (
                full_path
                and candidate.is_relative_to(dist_dir)
                and candidate.is_file()
            ):
                if full_path == "manifest.webmanifest":
                    return FileResponse(
                        str(candidate),
                        media_type="application/manifest+json",
                        headers={"Cache-Control": "no-cache"},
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
