"""Tests for base-directory project discovery, init (mkdir + git init), and git clone."""

from __future__ import annotations

import json
import os
import stat
import subprocess
from pathlib import Path

from asgi_lifespan import LifespanManager
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
import pytest

from app.git_checkpoint import create_checkpoint
from app.main import create_app
from app.routers import projects as projects_router

from tests.conftest import FakeLLMClient


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=str(cwd), check=True, capture_output=True, text=True)


def test_project_base_path_defaults(make_settings, tmp_path: Path, target_repo: Path) -> None:
    # 1. Fallback to target_repo.parent when neither project_base_dir nor allowed_project_roots is set
    s1 = make_settings(project_base_dir="", allowed_project_roots="")
    assert s1.project_base_path == target_repo.resolve().parent

    # 2. Fallback to first ALLOWED_PROJECT_ROOTS entry
    root_a = tmp_path / "root_a"
    root_b = tmp_path / "root_b"
    root_a.mkdir()
    root_b.mkdir()
    s2 = make_settings(project_base_dir="", allowed_project_roots=f"{root_a}, {root_b}")
    assert s2.project_base_path == root_a.resolve()

    # 3. Explicit PROJECT_BASE_DIR wins
    explicit = tmp_path / "explicit_base"
    s3 = make_settings(
        project_base_dir=str(explicit), allowed_project_roots=f"{root_a}, {root_b}"
    )
    assert s3.project_base_path == explicit.resolve()


def test_git_url_validation_and_inference() -> None:
    assert (
        projects_router._validate_git_url("https://github.com/totatake/LocalPilot.git")
        == "https://github.com/totatake/LocalPilot.git"
    )
    assert (
        projects_router._validate_git_url("git@github.com:totatake/LocalPilot.git")
        == "git@github.com:totatake/LocalPilot.git"
    )
    assert (
        projects_router._validate_git_url("ssh://git@github.com/totatake/LocalPilot.git")
        == "ssh://git@github.com/totatake/LocalPilot.git"
    )

    assert (
        projects_router._infer_repo_name_from_url("https://github.com/totatake/LocalPilot.git")
        == "LocalPilot"
    )
    assert (
        projects_router._infer_repo_name_from_url("git@github.com:totatake/MyApp.git")
        == "MyApp"
    )
    assert (
        projects_router._infer_repo_name_from_url("https://github.com/totatake/Demo/")
        == "Demo"
    )

    for bad_url in [
        "file:///etc/passwd",
        "/tmp/local-repo",
        "--upload-pack=sh",
        "https://github.com/user/repo with space.git",
        "",
    ]:
        with pytest.raises(HTTPException) as exc_info:
            projects_router._validate_git_url(bad_url)
        assert exc_info.value.status_code == 400


async def test_discover_projects_under_base_dir(make_settings, tmp_path: Path) -> None:
    # Non-existent base dir returns exists=False cleanly
    missing_base = tmp_path / "missing_base"
    s_missing = make_settings(project_base_dir=str(missing_base))
    app_missing = create_app(settings=s_missing, llm_client=FakeLLMClient([]))
    async with LifespanManager(app_missing):
        async with AsyncClient(transport=ASGITransport(app=app_missing), base_url="http://test") as client:
            health = (await client.get("/api/health")).json()
            assert health["project_base_dir"] == str(missing_base.resolve())

            resp = await client.get("/api/projects/discover")
            assert resp.status_code == 200
            data = resp.json()
            assert data["base_dir"] == str(missing_base.resolve())
            assert data["exists"] is False
            assert data["candidates"] == []

    # Populated base dir lists git & non-git folders, hides dotfiles, marks registered
    base = tmp_path / "projects_base"
    base.mkdir()
    git_dir = base / "AlphaApp"
    git_dir.mkdir()
    _git(git_dir, "init", "-b", "main")
    plain_dir = base / "BetaNotes"
    plain_dir.mkdir()
    hidden_dir = base / ".hidden_cache"
    hidden_dir.mkdir()
    (base / "notes.txt").write_text("not a dir\n", encoding="utf-8")

    s = make_settings(project_base_dir=str(base), allowed_project_roots=str(base))
    app = create_app(settings=s, llm_client=FakeLLMClient([]))
    async with LifespanManager(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            reg = await client.post("/api/projects", json={"path": str(git_dir)})
            assert reg.status_code == 201

            data = (await client.get("/api/projects/discover")).json()
            assert data["exists"] is True
            assert data["allowed_roots"] == [str(base.resolve())]
            by_name = {c["name"]: c for c in data["candidates"]}
            assert set(by_name.keys()) == {"AlphaApp", "BetaNotes"}
            assert by_name["AlphaApp"]["is_git_repo"] is True
            assert by_name["AlphaApp"]["already_registered"] is True
            assert by_name["BetaNotes"]["is_git_repo"] is False
            assert by_name["BetaNotes"]["already_registered"] is False


async def test_init_project_creates_git_repo_and_validates_slug(
    make_settings, tmp_path: Path
) -> None:
    base = tmp_path / "workspace"
    base.mkdir()
    allowed = tmp_path / "other_allowed"
    allowed.mkdir()

    # Enforce ALLOWED_PROJECT_ROOTS when base dir is outside
    s_denied = make_settings(project_base_dir=str(base), allowed_project_roots=str(allowed))
    app_denied = create_app(settings=s_denied, llm_client=FakeLLMClient([]))
    async with LifespanManager(app_denied):
        async with AsyncClient(transport=ASGITransport(app=app_denied), base_url="http://test") as client:
            r_denied = await client.post("/api/projects/init", json={"name": "BlockedApp"})
            assert r_denied.status_code == 403

    # Allowed init creates Git repo with initial commit compatible with shadow checkpoints
    s = make_settings(project_base_dir=str(base), allowed_project_roots=str(base))
    app = create_app(settings=s, llm_client=FakeLLMClient([]))
    async with LifespanManager(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            for bad_slug in ["../escape", "sub/dir", ".hidden", "-leading", "has space", ".git"]:
                r_bad = await client.post("/api/projects/init", json={"name": bad_slug})
                assert r_bad.status_code == 400, f"Expected 400 for {bad_slug!r}"

            r_ok = await client.post(
                "/api/projects/init",
                json={"name": "MyNewApp", "description": "Fresh project", "init_git": True},
            )
            assert r_ok.status_code == 201
            proj = r_ok.json()
            dest = base / "MyNewApp"
            assert proj["path"] == str(dest.resolve())
            assert proj["name"] == "MyNewApp"
            assert proj["is_git_repo"] is True
            assert (dest / "README.md").is_file()
            assert (dest / ".gitignore").is_file()
            assert "Fresh project" in (dest / "README.md").read_text(encoding="utf-8")

            # Shadow-ref checkpoint works immediately on the newly initialized repo
            cp = await create_checkpoint(dest, "cp-init-1", "smoke checkpoint")
            assert cp["git_ref"] == "refs/local-pilot/checkpoints/cp-init-1"

            # Duplicate directory rejected with 409
            r_dup = await client.post("/api/projects/init", json={"name": "MyNewApp"})
            assert r_dup.status_code == 409

            # Non-git project creation works too
            r_nogit = await client.post(
                "/api/projects/init",
                json={"name": "ScratchDir", "init_git": False},
            )
            assert r_nogit.status_code == 201
            assert r_nogit.json()["is_git_repo"] is False
            assert (base / "ScratchDir").is_dir()


async def test_clone_project_with_local_bare_repo(
    make_settings, tmp_path: Path, monkeypatch
) -> None:
    base = tmp_path / "clones_base"
    base.mkdir()

    # Create a real local bare repo to exercise _clone_repository end-to-end
    src = tmp_path / "src_repo"
    src.mkdir()
    _git(src, "init", "-b", "main")
    _git(src, "config", "user.name", "Tester")
    _git(src, "config", "user.email", "tester@example.com")
    (src / "hello.txt").write_text("hello clone\n", encoding="utf-8")
    _git(src, "add", "hello.txt")
    _git(src, "commit", "-m", "Initial")

    bare = tmp_path / "SampleClone.git"
    _git(tmp_path, "clone", "--bare", str(src), str(bare))

    s = make_settings(project_base_dir=str(base), allowed_project_roots=str(base))
    app = create_app(settings=s, llm_client=FakeLLMClient([]))
    async with LifespanManager(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # First ensure endpoint rejects file:// when real validator is active
            r_reject = await client.post(
                "/api/projects/clone",
                json={"url": f"file://{bare}", "name": "SampleClone"},
            )
            assert r_reject.status_code == 400

            # Bypass only URL scheme filter in this test to verify real git clone flow
            monkeypatch.setattr(projects_router, "_validate_git_url", lambda raw: raw.strip())
            r_ok = await client.post(
                "/api/projects/clone",
                json={"url": str(bare), "name": "SampleClone"},
            )
            assert r_ok.status_code == 201
            proj = r_ok.json()
            dest = base / "SampleClone"
            assert proj["path"] == str(dest.resolve())
            assert proj["is_git_repo"] is True
            assert (dest / "hello.txt").read_text(encoding="utf-8") == "hello clone\n"

            # Duplicate clone target rejected with 409
            r_dup = await client.post(
                "/api/projects/clone",
                json={"url": str(bare), "name": "SampleClone"},
            )
            assert r_dup.status_code == 409


async def test_startup_without_target_project_dir_and_legacy_unlock(
    make_settings, tmp_path: Path
) -> None:
    base = tmp_path / "base_only"
    base.mkdir()
    settings = make_settings(
        target_project_dir="",
        project_base_dir=str(base),
        allowed_project_roots=str(base),
    )
    app = create_app(settings=settings, llm_client=FakeLLMClient([]))

    async with LifespanManager(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # 0 projects on initial startup when TARGET_PROJECT_DIR is omitted
            assert (await client.get("/api/projects")).json() == []
            health = (await client.get("/api/health")).json()
            assert health["ok"] is True
            assert health["project_count"] == 0
            assert health["project_base_dir"] == str(base.resolve())

            # Creating a session before any project exists returns 400
            r_no_proj = await client.post("/api/sessions", json={"title": "Wait"})
            assert r_no_proj.status_code == 400

            # Initialize a project via /init -> session creation binds automatically
            created = await client.post("/api/projects/init", json={"name": "FirstApp"})
            assert created.status_code == 201
            pid = created.json()["id"]

            sess = await client.post("/api/sessions", json={"title": "Auto Bind"})
            assert sess.status_code == 201
            assert sess.json()["project_id"] == pid

            # Deleting that project is allowed
            del_resp = await client.delete(f"/api/projects/{pid}")
            assert del_resp.status_code == 204

            # Legacy 'default' DB row becomes unlocked when TARGET_PROJECT_DIR is unset
            legacy_dir = base / "LegacyRepo"
            legacy_dir.mkdir()
            await app.state.db.ensure_default_project(legacy_dir)

            listed = (await client.get("/api/projects")).json()
            assert len(listed) == 1
            assert listed[0]["id"] == "default"
            assert listed[0]["is_default"] is False

            del_legacy = await client.delete("/api/projects/default")
            assert del_legacy.status_code == 204


async def test_pwa_manifest_and_sw_headers(make_settings, tmp_path: Path) -> None:
    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()
    (dist_dir / "index.html").write_text("<!doctype html><title>LocalPilot</title>", encoding="utf-8")
    (dist_dir / "manifest.webmanifest").write_text('{"id":"/","name":"LocalPilot"}', encoding="utf-8")
    (dist_dir / "sw.js").write_text('const CACHE_NAME = "localpilot-v5";', encoding="utf-8")

    settings = make_settings(
        target_project_dir="",
        project_base_dir=str(tmp_path),
        frontend_dist_dir=str(dist_dir),
    )
    app = create_app(settings=settings, llm_client=FakeLLMClient([]))

    async with LifespanManager(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            head_manifest = await client.head("/manifest.webmanifest")
            assert head_manifest.status_code == 200
            assert "application/manifest+json" in head_manifest.headers.get("content-type", "")
            assert head_manifest.headers.get("cache-control") == "no-cache"
            assert "Host" in head_manifest.headers.get("vary", "")
            assert head_manifest.content == b""

            sw_resp = await client.get("/sw.js")
            assert sw_resp.status_code == 200
            assert sw_resp.headers.get("cache-control") == "no-cache"
            assert sw_resp.headers.get("service-worker-allowed") == "/"


async def test_pwa_manifest_origin_variants(make_settings, tmp_path: Path) -> None:
    dist_dir = tmp_path / "dist"
    icons_dir = dist_dir / "icons"
    icons_dir.mkdir(parents=True)
    default_icons = [
        {"src": "/icons/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
        {"src": "/icons/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
    ]
    (dist_dir / "index.html").write_text("<!doctype html><title>LocalPilot</title>", encoding="utf-8")
    (dist_dir / "manifest.webmanifest").write_text(
        json.dumps({"id": "/", "name": "LocalPilot", "short_name": "LocalPilot", "icons": default_icons}),
        encoding="utf-8",
    )
    for name in ("icon-lan-192.png", "icon-lan-512.png", "icon-lan-maskable-512.png"):
        (icons_dir / name).write_bytes(b"png")

    settings = make_settings(
        target_project_dir="",
        project_base_dir=str(tmp_path),
        frontend_dist_dir=str(dist_dir),
    )
    app = create_app(settings=settings, llm_client=FakeLLMClient([]))

    async with LifespanManager(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # Loopback -> default
            r_local = await client.get("/manifest.webmanifest", headers={"Host": "127.0.0.1:8000"})
            assert r_local.status_code == 200
            d_local = r_local.json()
            assert d_local["name"] == "LocalPilot"
            assert d_local["short_name"] == "LocalPilot"
            assert [i["src"] for i in d_local["icons"]] == ["/icons/icon-192.png", "/icons/icon-512.png"]

            # LAN private IP -> LocalPilot LAN + emerald icons
            r_lan = await client.get("/manifest.webmanifest", headers={"Host": "192.168.1.25:8000"})
            assert r_lan.status_code == 200
            d_lan = r_lan.json()
            assert d_lan["name"] == "LocalPilot LAN"
            assert d_lan["short_name"] == "LocalPilot LAN"
            assert [i["src"] for i in d_lan["icons"]] == [
                "/icons/icon-lan-192.png",
                "/icons/icon-lan-512.png",
                "/icons/icon-lan-maskable-512.png",
            ]

            # Tailscale via X-Forwarded-Host -> LocalPilot TS + default icons
            r_ts_xfh = await client.get(
                "/manifest.webmanifest",
                headers={"Host": "127.0.0.1:8000", "X-Forwarded-Host": "ruby.tail1234.ts.net"},
            )
            assert r_ts_xfh.status_code == 200
            d_ts_xfh = r_ts_xfh.json()
            assert d_ts_xfh["name"] == "LocalPilot TS"
            assert d_ts_xfh["short_name"] == "LocalPilot TS"
            assert [i["src"] for i in d_ts_xfh["icons"]] == ["/icons/icon-192.png", "/icons/icon-512.png"]

            # Tailscale via Tailscale-User-Login header -> LocalPilot TS
            r_ts_hdr = await client.get(
                "/manifest.webmanifest",
                headers={"Host": "192.168.1.25:8000", "Tailscale-User-Login": "user@example.com"},
            )
            assert r_ts_hdr.status_code == 200
            assert r_ts_hdr.json()["name"] == "LocalPilot TS"

            # Tailscale via CGNAT IPv4 -> LocalPilot TS
            r_ts_ip = await client.get("/manifest.webmanifest", headers={"Host": "100.67.4.7:8000"})
            assert r_ts_ip.status_code == 200
            assert r_ts_ip.json()["name"] == "LocalPilot TS"

            # HEAD matches content length and empty body
            h_lan = await client.head("/manifest.webmanifest", headers={"Host": "192.168.1.25:8000"})
            assert h_lan.status_code == 200
            assert "application/manifest+json" in h_lan.headers.get("content-type", "")
            assert h_lan.headers.get("cache-control") == "no-cache"
            assert "Host" in h_lan.headers.get("vary", "")
            assert int(h_lan.headers.get("content-length", "0")) == len(r_lan.content)
            assert h_lan.content == b""


async def test_pwa_manifest_custom_names_and_missing_lan_icons(make_settings, tmp_path: Path) -> None:
    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()
    default_icons = [
        {"src": "/icons/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
    ]
    (dist_dir / "index.html").write_text("<!doctype html><title>LP</title>", encoding="utf-8")
    (dist_dir / "manifest.webmanifest").write_text(
        json.dumps({"id": "/", "name": "LocalPilot", "icons": default_icons}),
        encoding="utf-8",
    )

    settings = make_settings(
        target_project_dir="",
        project_base_dir=str(tmp_path),
        frontend_dist_dir=str(dist_dir),
        pwa_name="LP Main",
        pwa_name_lan="LP Home",
        pwa_name_tailscale="LP Remote",
    )
    app = create_app(settings=settings, llm_client=FakeLLMClient([]))

    async with LifespanManager(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            r_def = await client.get("/manifest.webmanifest", headers={"Host": "127.0.0.1:8000"})
            assert r_def.json()["name"] == "LP Main"

            r_lan = await client.get("/manifest.webmanifest", headers={"Host": "192.168.10.5:8000"})
            d_lan = r_lan.json()
            assert d_lan["name"] == "LP Home"
            # Missing LAN icon files fall back safely to manifest's original icons
            assert [i["src"] for i in d_lan["icons"]] == ["/icons/icon-192.png"]

            r_ts = await client.get("/manifest.webmanifest", headers={"Host": "pc.tailnet.ts.net"})
            assert r_ts.json()["name"] == "LP Remote"


async def test_delete_directory_endpoint_validations_and_guards(
    make_settings, tmp_path: Path, monkeypatch
) -> None:
    base = tmp_path / "projects_base"
    base.mkdir()
    outside = tmp_path / "outside_dir"
    outside.mkdir()
    (outside / "secret.txt").write_text("do not delete\n", encoding="utf-8")

    # Symlink inside base pointing outside base
    symlink_entry = base / "EscapeLink"
    symlink_entry.symlink_to(outside, target_is_directory=True)

    # Unregistered folder containing read-only .git/objects file & dir
    unreg = base / "DisposableRepo"
    obj_dir = unreg / ".git" / "objects" / "ab"
    obj_dir.mkdir(parents=True)
    ro_obj = obj_dir / "cdef1234"
    ro_obj.write_bytes(b"readonly-git-object")
    os.chmod(ro_obj, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
    os.chmod(obj_dir, stat.S_IRUSR | stat.S_IXUSR | stat.S_IRGRP | stat.S_IXGRP)

    # Registered folder inside base
    reg_dir = base / "RegisteredRepo"
    reg_dir.mkdir()
    (reg_dir / "README.md").write_text("# Registered\n", encoding="utf-8")

    # Folder with active work (running session / active preview)
    busy_dir = base / "BusyRepo"
    busy_dir.mkdir()
    (busy_dir / "keep.txt").write_text("keep\n", encoding="utf-8")

    settings = make_settings(
        target_project_dir="",
        project_base_dir=str(base),
        allowed_project_roots=str(base),
    )
    app = create_app(settings=settings, llm_client=FakeLLMClient([]))

    try:
        async with LifespanManager(app):
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                # Register RegisteredRepo and BusyRepo
                r_reg = await client.post("/api/projects", json={"path": str(reg_dir)})
                assert r_reg.status_code == 201
                reg_id = r_reg.json()["id"]
                assert r_reg.json()["folder_name"] == "RegisteredRepo"
                assert r_reg.json()["can_delete_directory"] is True

                r_busy = await client.post("/api/projects", json={"path": str(busy_dir)})
                assert r_busy.status_code == 201
                busy_id = r_busy.json()["id"]

                # Discover marks normal dirs as deletable and excludes symlinks resolving outside ALLOWED_PROJECT_ROOTS
                disc = (await client.get("/api/projects/discover")).json()
                by_name = {c["name"]: c for c in disc["candidates"]}
                assert by_name["DisposableRepo"]["can_delete_directory"] is True
                assert "EscapeLink" not in by_name

                # Wrong confirm_name -> 400, folder untouched
                r_mismatch = await client.post(
                    "/api/projects/directories/delete",
                    json={"name": "DisposableRepo", "confirm_name": "WrongName"},
                )
                assert r_mismatch.status_code == 400
                assert unreg.exists()

                # Invalid slugs / path traversal -> 400
                for bad_slug in ["../etc", "a/b", ".git", ".hidden", "has space"]:
                    r_bad = await client.post(
                        "/api/projects/directories/delete",
                        json={"name": bad_slug, "confirm_name": bad_slug},
                    )
                    assert r_bad.status_code == 400, f"Expected 400 for {bad_slug!r}"

                # Symlink pointing outside -> 400, symlink and target untouched
                r_sym = await client.post(
                    "/api/projects/directories/delete",
                    json={"name": "EscapeLink", "confirm_name": "EscapeLink"},
                )
                assert r_sym.status_code == 400
                assert symlink_entry.is_symlink()
                assert (outside / "secret.txt").is_file()

                # Missing folder -> 404
                r_missing = await client.post(
                    "/api/projects/directories/delete",
                    json={"name": "NoSuchDir", "confirm_name": "NoSuchDir"},
                )
                assert r_missing.status_code == 404

                # Active session guard -> 409, folder untouched
                sess_resp = await client.post(
                    "/api/sessions", json={"title": "Busy", "project_id": busy_id}
                )
                assert sess_resp.status_code == 201
                busy_sid = sess_resp.json()["id"]

                orig_is_running = app.state.session_manager.is_running
                monkeypatch.setattr(
                    app.state.session_manager,
                    "is_running",
                    lambda sid: True if sid == busy_sid else orig_is_running(sid),
                )
                r_running = await client.post(
                    "/api/projects/directories/delete",
                    json={"name": "BusyRepo", "confirm_name": "BusyRepo"},
                )
                assert r_running.status_code == 409
                assert busy_dir.exists()
                monkeypatch.setattr(app.state.session_manager, "is_running", orig_is_running)

                # Active background preview guard -> 409, folder untouched
                orig_active_cnt = app.state.preview_manager.count_active_for_session
                monkeypatch.setattr(
                    app.state.preview_manager,
                    "count_active_for_session",
                    lambda sid: 1 if sid == busy_sid else orig_active_cnt(sid),
                )
                r_preview = await client.post(
                    "/api/projects/directories/delete",
                    json={"name": "BusyRepo", "confirm_name": "BusyRepo"},
                )
                assert r_preview.status_code == 409
                assert busy_dir.exists()
                monkeypatch.setattr(
                    app.state.preview_manager, "count_active_for_session", orig_active_cnt
                )

                # Unregistered folder with read-only .git/objects -> 200, completely deleted
                r_del_unreg = await client.post(
                    "/api/projects/directories/delete",
                    json={"name": "DisposableRepo", "confirm_name": "DisposableRepo"},
                )
                assert r_del_unreg.status_code == 200
                data_unreg = r_del_unreg.json()
                assert data_unreg["deleted"] is True
                assert data_unreg["name"] == "DisposableRepo"
                assert data_unreg["unregistered_project_id"] is None
                assert not unreg.exists()

                # Registered folder -> 200, DB record removed & disk deleted
                r_del_reg = await client.post(
                    "/api/projects/directories/delete",
                    json={"name": "RegisteredRepo", "confirm_name": "RegisteredRepo"},
                )
                assert r_del_reg.status_code == 200
                data_reg = r_del_reg.json()
                assert data_reg["deleted"] is True
                assert data_reg["unregistered_project_id"] == reg_id
                assert not reg_dir.exists()
                remaining_ids = {p["id"] for p in (await client.get("/api/projects")).json()}
                assert reg_id not in remaining_ids
    finally:
        # Ensure pytest tmp_path cleanup succeeds even if an earlier assertion failed
        if obj_dir.exists():
            os.chmod(obj_dir, stat.S_IRWXU)
        if ro_obj.exists():
            os.chmod(ro_obj, stat.S_IRUSR | stat.S_IWUSR)


async def test_delete_project_unregister_vs_delete_files_and_outside_base(
    make_settings, tmp_path: Path
) -> None:
    base = tmp_path / "base"
    base.mkdir()
    outside_root = tmp_path / "extra_root"
    outside_root.mkdir()

    keep_dir = base / "KeepFilesRepo"
    keep_dir.mkdir()
    (keep_dir / "main.py").write_text("print('keep')\n", encoding="utf-8")

    wipe_dir = base / "WipeFilesRepo"
    wipe_dir.mkdir()
    (wipe_dir / "main.py").write_text("print('wipe')\n", encoding="utf-8")

    outside_dir = outside_root / "OutsideRepo"
    outside_dir.mkdir()
    (outside_dir / "main.py").write_text("print('outside')\n", encoding="utf-8")

    settings = make_settings(
        target_project_dir="",
        project_base_dir=str(base),
        allowed_project_roots=f"{base},{outside_root}",
    )
    app = create_app(settings=settings, llm_client=FakeLLMClient([]))

    async with LifespanManager(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            r_keep = await client.post("/api/projects", json={"path": str(keep_dir)})
            r_wipe = await client.post("/api/projects", json={"path": str(wipe_dir)})
            r_out = await client.post("/api/projects", json={"path": str(outside_dir)})
            assert r_keep.status_code == 201
            assert r_wipe.status_code == 201
            assert r_out.status_code == 201

            keep_id = r_keep.json()["id"]
            wipe_id = r_wipe.json()["id"]
            out_id = r_out.json()["id"]
            assert r_wipe.json()["can_delete_directory"] is True
            assert r_out.json()["can_delete_directory"] is False

            # Default delete_files=false unregisters DB only and keeps folder
            r_unreg = await client.delete(f"/api/projects/{keep_id}")
            assert r_unreg.status_code == 204
            assert keep_dir.is_dir()
            assert (keep_dir / "main.py").is_file()

            # delete_files=true with wrong confirm_name -> 400, keeps both DB and disk
            r_wrong = await client.delete(
                f"/api/projects/{wipe_id}",
                params={"delete_files": "true", "confirm_name": "WrongRepo"},
            )
            assert r_wrong.status_code == 400
            assert wipe_dir.is_dir()
            assert any(p["id"] == wipe_id for p in (await client.get("/api/projects")).json())

            # delete_files=true with matching confirm_name -> 204, deletes both DB and disk
            r_ok = await client.delete(
                f"/api/projects/{wipe_id}",
                params={"delete_files": "true", "confirm_name": "WipeFilesRepo"},
            )
            assert r_ok.status_code == 204
            assert not wipe_dir.exists()
            assert not any(p["id"] == wipe_id for p in (await client.get("/api/projects")).json())

            # Outside PROJECT_BASE_DIR rejects delete_files=true even with matching name
            r_out_del = await client.delete(
                f"/api/projects/{out_id}",
                params={"delete_files": "true", "confirm_name": "OutsideRepo"},
            )
            assert r_out_del.status_code == 400
            assert outside_dir.is_dir()
            assert (outside_dir / "main.py").is_file()
            assert any(p["id"] == out_id for p in (await client.get("/api/projects")).json())



