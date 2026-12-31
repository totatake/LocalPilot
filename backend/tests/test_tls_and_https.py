"""Tests for built-in local CA certificate manager and GET /api/tls/ca.crt endpoint."""

from __future__ import annotations

import ipaddress
import ssl
import stat
from pathlib import Path

from asgi_lifespan import LifespanManager
from cryptography import x509
from cryptography.x509.oid import ExtendedKeyUsageOID
from httpx import ASGITransport, AsyncClient
import pytest

from app.main import create_app
from app.tls_manager import init_tls_certificates, inspect_tls_status

from tests.conftest import FakeLLMClient


def test_init_tls_certificates_generation_reuse_and_force(tmp_path: Path) -> None:
    certs_dir = tmp_path / "certs"
    info1 = init_tls_certificates(certs_dir, ["192.168.1.50", "localpilot.lan"])
    ca_cert = Path(info1["ca_cert"])
    ca_key = Path(info1["ca_key"])
    srv_cert = Path(info1["server_cert"])
    srv_key = Path(info1["server_key"])

    assert info1["ca_reused"] is False
    assert info1["primary_host"] == "192.168.1.50"
    assert "192.168.1.50" in info1["sans"]
    assert "localpilot.lan" in info1["sans"]
    assert "127.0.0.1" in info1["sans"]
    assert "localhost" in info1["sans"]

    # Private keys must have 0o600 permissions
    assert stat.S_IMODE(ca_key.stat().st_mode) == 0o600
    assert stat.S_IMODE(srv_key.stat().st_mode) == 0o600
    assert ca_cert.is_file()
    assert srv_cert.is_file()

    # Validate X.509 extensions
    ca_obj = x509.load_pem_x509_certificate(ca_cert.read_bytes())
    srv_obj = x509.load_pem_x509_certificate(srv_cert.read_bytes())

    ca_bc = ca_obj.extensions.get_extension_for_class(x509.BasicConstraints)
    assert ca_bc.critical is True
    assert ca_bc.value.ca is True

    srv_bc = srv_obj.extensions.get_extension_for_class(x509.BasicConstraints)
    assert srv_bc.critical is True
    assert srv_bc.value.ca is False

    eku = srv_obj.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    assert ExtendedKeyUsageOID.SERVER_AUTH in eku

    san = srv_obj.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    ips = san.get_values_for_type(x509.IPAddress)
    dns = san.get_values_for_type(x509.DNSName)
    assert ipaddress.ip_address("192.168.1.50") in ips
    assert ipaddress.ip_address("127.0.0.1") in ips
    assert "localpilot.lan" in dns
    assert "localhost" in dns

    # SSLContext can load cert + key and trust the CA
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(certfile=str(srv_cert), keyfile=str(srv_key))
    client_ctx = ssl.create_default_context(cafile=str(ca_cert))
    assert client_ctx is not None

    # Reuse existing CA when force_ca=False
    info2 = init_tls_certificates(certs_dir, ["192.168.1.51"])
    assert info2["ca_reused"] is True
    assert info2["ca_sha256"] == info1["ca_sha256"]
    assert "192.168.1.51" in info2["sans"]

    # Force CA regeneration
    info3 = init_tls_certificates(certs_dir, ["192.168.1.51"], force_ca=True)
    assert info3["ca_reused"] is False
    assert info3["ca_sha256"] != info1["ca_sha256"]

    # Status inspector
    st = inspect_tls_status(ca_cert, srv_cert)
    assert st["ca"]["exists"] is True
    assert st["ca"]["common_name"] == "LocalPilot Local CA"
    assert st["server"]["exists"] is True
    assert "192.168.1.51" in st["server"]["sans"]


def test_init_tls_certificates_rejects_port_or_invalid_host(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        init_tls_certificates(tmp_path / "certs", ["192.168.1.10:8443"])
    with pytest.raises(ValueError):
        init_tls_certificates(tmp_path / "certs", ["bad host/name"])


async def test_ca_download_endpoint_and_key_guard(make_settings, tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    settings = make_settings(data_dir=str(data_dir))
    app = create_app(settings=settings, llm_client=FakeLLMClient([]))

    async with LifespanManager(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            missing = await client.get("/api/tls/ca.crt")
            assert missing.status_code == 404

            info = init_tls_certificates(data_dir / "certs", ["127.0.0.1"])
            ok = await client.get("/api/tls/ca.crt")
            assert ok.status_code == 200
            assert "application/x-x509-ca-cert" in ok.headers.get("content-type", "")
            assert ok.headers.get("cache-control") == "no-cache"
            assert ok.content == Path(info["ca_cert"]).read_bytes()
            assert b"BEGIN CERTIFICATE" in ok.content
            assert b"PRIVATE KEY" not in ok.content

            # Misconfigured path pointing at a private key must be rejected
            bad_settings = make_settings(
                data_dir=str(data_dir),
                tls_ca_cert_file=info["server_key"],
            )
            bad_app = create_app(settings=bad_settings, llm_client=FakeLLMClient([]))
            async with LifespanManager(bad_app):
                async with AsyncClient(
                    transport=ASGITransport(app=bad_app), base_url="http://test"
                ) as bad_client:
                    rejected = await bad_client.get("/api/tls/ca.crt")
                    assert rejected.status_code == 400
