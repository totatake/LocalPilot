"""Tests for the all-in-one ./localpilot management CLI."""

from __future__ import annotations

import json
import os
import socket
import ssl
import stat
import subprocess
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
CLI_PATH = REPO_ROOT / "localpilot"


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _run_cli(
    *args: str,
    env_file: Path | None = None,
    extra_env: dict[str, str] | None = None,
    timeout: float = 30.0,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    if env_file is not None:
        env["LOCALPILOT_ENV_FILE"] = str(env_file)
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [str(CLI_PATH), *args],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def test_cli_help_lists_core_commands() -> None:
    res = _run_cli("help")
    assert res.returncode == 0
    for cmd in ("setup", "start", "stop", "update", "tailscale", "tls", "link", "service"):
        assert cmd in res.stdout


def test_cli_build_is_fast_noop_when_up_to_date() -> None:
    dist_index = REPO_ROOT / "frontend" / "dist" / "index.html"
    assert dist_index.is_file(), "frontend/dist/index.html should exist before CLI build test"
    res = _run_cli("build", timeout=20.0)
    assert res.returncode == 0, res.stderr
    assert "up to date" in res.stdout


def test_cli_setup_yes_creates_env_without_prompt(tmp_path: Path) -> None:
    env_file = tmp_path / "custom.env"
    res = _run_cli("setup", "--yes", env_file=env_file, timeout=30.0)
    assert res.returncode == 0, res.stderr
    assert env_file.is_file()
    content = env_file.read_text(encoding="utf-8")
    assert "PROJECT_BASE_DIR=" in content
    assert "LLM_BASE_URL=" in content
    assert "Setup complete!" in res.stdout


def test_cli_start_status_logs_stop_lifecycle(tmp_path: Path) -> None:
    port = _find_free_port()
    base_dir = tmp_path / "projects"
    data_dir = tmp_path / "data"
    base_dir.mkdir()
    data_dir.mkdir()

    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "HOST=127.0.0.1",
                f"PORT={port}",
                f"DATA_DIR={data_dir}",
                f"DATABASE_PATH={data_dir / 'test.db'}",
                f"PROJECT_BASE_DIR={base_dir}",
                "LLM_BASE_URL=http://127.0.0.1:19998/v1",
                "LLM_MODEL=cli-test-model",
                "TAILSCALE_SERVE=false",
                "PUSH_ENABLED=false",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    try:
        started = _run_cli("start", env_file=env_file, timeout=30.0)
        assert started.returncode == 0, f"stdout={started.stdout}\nstderr={started.stderr}"
        assert "Running (PID:" in started.stdout
        assert (data_dir / "localpilot.pid").is_file()

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=3.0) as r:
            assert r.status == 200
            health = json.loads(r.read().decode("utf-8"))
            assert health["ok"] is True
            assert health["project_base_dir"] == str(base_dir.resolve())

        status = _run_cli("status", env_file=env_file, timeout=15.0)
        assert status.returncode == 0, status.stderr
        assert "Status: RUNNING" in status.stdout
        assert "ok=True" in status.stdout

        logs = _run_cli("logs", env_file=env_file, timeout=10.0)
        assert logs.returncode == 0, logs.stderr
        assert "Uvicorn running" in logs.stdout or "Application startup complete" in logs.stdout
    finally:
        stopped = _run_cli("stop", env_file=env_file, timeout=15.0)
        assert stopped.returncode == 0, stopped.stderr
        assert not (data_dir / "localpilot.pid").exists()


def test_cli_tailscale_serve_never_uses_funnel(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log_file = tmp_path / "ts_calls.log"
    mock_ts = bin_dir / "tailscale"
    mock_ts.write_text(
        f"""#!/usr/bin/env bash
echo "$*" >> "{log_file}"
if [ "$1" = "status" ] && [ "${{2:-}}" = "--json" ]; then
  echo '{{"Self": {{"DNSName": "mock-pc.tailtest.ts.net."}}}}'
  exit 0
fi
if [ "$1" = "serve" ] && [ "${{2:-}}" = "status" ]; then
  echo "https://mock-pc.tailtest.ts.net (tailnet only)"
  exit 0
fi
exit 0
""",
        encoding="utf-8",
    )
    mock_ts.chmod(mock_ts.stat().st_mode | stat.S_IXUSR)

    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "PORT=8123",
                "TAILSCALE_SERVE=true",
                "TAILSCALE_SERVE_PORT=443",
                f"DATA_DIR={tmp_path / 'data'}",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    extra_env = {"PATH": f"{bin_dir}:{os.environ.get('PATH', '')}"}

    on_res = _run_cli("tailscale", "on", env_file=env_file, extra_env=extra_env)
    assert on_res.returncode == 0, on_res.stderr
    assert "https://mock-pc.tailtest.ts.net/" in on_res.stdout

    st_res = _run_cli("tailscale", "status", env_file=env_file, extra_env=extra_env)
    assert st_res.returncode == 0, st_res.stderr
    assert "tailnet only" in st_res.stdout

    off_res = _run_cli("tailscale", "off", env_file=env_file, extra_env=extra_env)
    assert off_res.returncode == 0, off_res.stderr

    calls = log_file.read_text(encoding="utf-8")
    assert "serve --bg --https=443 http://127.0.0.1:8123" in calls
    assert "serve status" in calls
    assert "serve --https=443 off" in calls
    assert "funnel" not in calls.lower()


def test_cli_tls_init_dual_http_https_and_off(tmp_path: Path) -> None:
    http_port = _find_free_port()
    https_port = _find_free_port()
    while https_port == http_port:
        https_port = _find_free_port()

    base_dir = tmp_path / "projects"
    data_dir = tmp_path / "data"
    base_dir.mkdir()
    data_dir.mkdir()

    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "HOST=0.0.0.0",
                f"PORT={http_port}",
                f"DATA_DIR={data_dir}",
                f"DATABASE_PATH={data_dir / 'test.db'}",
                f"PROJECT_BASE_DIR={base_dir}",
                "LLM_BASE_URL=http://127.0.0.1:19998/v1",
                "LLM_MODEL=cli-test-model",
                "TAILSCALE_SERVE=false",
                "PUSH_ENABLED=false",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    try:
        init_res = _run_cli(
            "tls",
            "init",
            "127.0.0.1",
            "--port",
            str(https_port),
            "--http-local-only",
            env_file=env_file,
            timeout=30.0,
        )
        assert init_res.returncode == 0, f"stdout={init_res.stdout}\nstderr={init_res.stderr}"
        assert "LAN HTTPS certificates ready" in init_res.stdout
        assert "HOST=127.0.0.1" in env_file.read_text(encoding="utf-8")

        ca_file = data_dir / "certs" / "localpilot-ca.crt"
        assert ca_file.is_file()

        started = _run_cli("start", env_file=env_file, timeout=30.0)
        assert started.returncode == 0, f"stdout={started.stdout}\nstderr={started.stderr}"
        assert f"https://127.0.0.1:{https_port}/" in started.stdout

        with urllib.request.urlopen(f"http://127.0.0.1:{http_port}/api/health", timeout=3.0) as r:
            assert r.status == 200
            h_http = json.loads(r.read().decode("utf-8"))
            assert h_http["ok"] is True
            assert h_http["https_enabled"] is True
            assert h_http["https_port"] == https_port

        ssl_ctx = ssl.create_default_context(cafile=str(ca_file))
        with urllib.request.urlopen(
            f"https://127.0.0.1:{https_port}/api/health", context=ssl_ctx, timeout=3.0
        ) as r_tls:
            assert r_tls.status == 200
            h_https = json.loads(r_tls.read().decode("utf-8"))
            assert h_https["ok"] is True
            assert h_https["https_enabled"] is True

        with urllib.request.urlopen(
            f"https://127.0.0.1:{https_port}/api/tls/ca.crt", context=ssl_ctx, timeout=3.0
        ) as r_ca:
            assert r_ca.status == 200
            assert r_ca.read() == ca_file.read_bytes()

        tls_st = _run_cli("tls", "status", env_file=env_file, timeout=15.0)
        assert tls_st.returncode == 0, tls_st.stderr
        assert "ENABLED" in tls_st.stdout
        assert "LocalPilot Local CA" in tls_st.stdout

        st = _run_cli("status", env_file=env_file, timeout=15.0)
        assert st.returncode == 0, st.stderr
        assert "LAN HTTPS" in st.stdout
        assert "https=True" in st.stdout

        off_res = _run_cli("tls", "off", env_file=env_file, timeout=30.0)
        assert off_res.returncode == 0, off_res.stderr
        assert "HTTPS_ENABLED=false" in env_file.read_text(encoding="utf-8")
        with urllib.request.urlopen(f"http://127.0.0.1:{http_port}/api/health", timeout=3.0) as r2:
            assert r2.status == 200
            assert json.loads(r2.read().decode("utf-8"))["https_enabled"] is False
    finally:
        stopped = _run_cli("stop", env_file=env_file, timeout=15.0)
        assert stopped.returncode == 0, stopped.stderr
        assert not (data_dir / "localpilot.pid").exists()

