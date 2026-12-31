"""Single-process server runner supporting optional dual HTTP (Tailscale Serve) + HTTPS (LAN)."""

from __future__ import annotations

import asyncio
import logging
import signal
import sys

import uvicorn

from app.config import Settings
from app.main import create_app

logger = logging.getLogger("localpilot.server")


async def _serve_dual(cfg: Settings, app) -> int:
    http_config = uvicorn.Config(
        app,
        host=cfg.host,
        port=cfg.port,
        lifespan="on",
        log_level="info",
    )
    https_config = uvicorn.Config(
        app,
        host=cfg.https_host,
        port=cfg.https_port,
        ssl_certfile=str(cfg.tls_cert_path),
        ssl_keyfile=str(cfg.tls_key_path),
        lifespan="off",
        log_level="info",
    )

    http_server = uvicorn.Server(http_config)
    https_server = uvicorn.Server(https_config)
    # Manage signals centrally so shutdown drains HTTPS before HTTP tears down lifespan.
    http_server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
    https_server.install_signal_handlers = lambda: None  # type: ignore[method-assign]

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    def _request_stop() -> None:
        stop_event.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _request_stop)
        except NotImplementedError:
            pass

    http_task = asyncio.create_task(http_server.serve(), name="localpilot-http")
    https_task: asyncio.Task[None] | None = None
    exit_code = 0

    try:
        # Wait for HTTP server + FastAPI lifespan startup before exposing HTTPS listener.
        while not http_server.started:
            if http_task.done():
                exc = http_task.exception() if not http_task.cancelled() else None
                if exc:
                    logger.error("HTTP server failed during startup: %s", exc)
                return 1
            if stop_event.is_set():
                http_server.should_exit = True
                await http_task
                return 0
            await asyncio.sleep(0.05)

        https_task = asyncio.create_task(https_server.serve(), name="localpilot-https")
        while not https_server.started:
            if https_task.done():
                exc = https_task.exception() if not https_task.cancelled() else None
                if exc:
                    logger.error("HTTPS server failed during startup: %s", exc)
                else:
                    logger.error("HTTPS server exited during startup.")
                exit_code = 1
                return exit_code
            if stop_event.is_set():
                break
            await asyncio.sleep(0.05)

        while not stop_event.is_set():
            if http_task.done() or https_task.done():
                if not stop_event.is_set():
                    logger.error("One of the server listeners exited unexpectedly; shutting down.")
                    exit_code = 1
                break
            await asyncio.sleep(0.1)
    finally:
        if https_task is not None and not https_task.done():
            https_server.should_exit = True
            await https_task
        elif https_task is not None:
            try:
                await https_task
            except Exception:
                pass
        if not http_task.done():
            http_server.should_exit = True
            await http_task
        else:
            try:
                await http_task
            except Exception:
                pass

    return exit_code


def main() -> int:
    cfg = Settings()
    app = create_app(cfg)

    if not cfg.https_enabled:
        uvicorn.run(app, host=cfg.host, port=cfg.port, log_level="info")
        return 0

    if not cfg.tls_cert_path.is_file() or not cfg.tls_key_path.is_file():
        print(
            "[localpilot] ERROR: HTTPS_ENABLED=true but TLS cert/key files were not found.\n"
            f"  cert: {cfg.tls_cert_path}\n"
            f"  key : {cfg.tls_key_path}\n"
            "  Run './localpilot tls init <LAN_IP>' to generate them.",
            file=sys.stderr,
        )
        return 1

    if cfg.https_port <= 0 or cfg.https_port == cfg.port:
        print(
            f"[localpilot] ERROR: Invalid HTTPS_PORT={cfg.https_port} (must be > 0 and differ from PORT={cfg.port}).",
            file=sys.stderr,
        )
        return 1

    return asyncio.run(_serve_dual(cfg, app))


if __name__ == "__main__":
    raise SystemExit(main())
