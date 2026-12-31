"""Built-in local Certificate Authority (CA) and LAN server TLS certificate manager."""

from __future__ import annotations

import argparse
import datetime as dt
import ipaddress
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

CA_CERT_FILENAME = "localpilot-ca.crt"
CA_KEY_FILENAME = "localpilot-ca.key"
SERVER_CERT_FILENAME = "localpilot-server.crt"
SERVER_KEY_FILENAME = "localpilot-server.key"

_DNS_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$", re.IGNORECASE)


def _write_private_key(path: Path, pem_bytes: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, pem_bytes)
    finally:
        os.close(fd)
    os.chmod(path, 0o600)


def _write_public_cert(path: Path, pem_bytes: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(pem_bytes)
    os.chmod(path, 0o644)


def _format_fingerprint_sha256(cert: x509.Certificate) -> str:
    digest = cert.fingerprint(hashes.SHA256()).hex().upper()
    return ":".join(digest[i : i + 2] for i in range(0, len(digest), 2))


def _parse_san_entry(raw_host: str) -> tuple[str, x509.GeneralName]:
    host = raw_host.strip()
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1].strip()
    if not host:
        raise ValueError("Host/IP entry cannot be empty.")
    if any(ch in host for ch in (" ", "\t", "\n", "\r", "/", "\\")) or any(
        ord(ch) < 32 for ch in host
    ):
        raise ValueError(f"Invalid host/IP value: {raw_host!r}")

    try:
        ip = ipaddress.ip_address(host)
        return str(ip), x509.IPAddress(ip)
    except ValueError:
        pass

    if ":" in host:
        raise ValueError(f"Host must not include a port number: {raw_host!r}")

    dns = host.rstrip(".").lower()
    if not dns or len(dns) > 253:
        raise ValueError(f"Invalid DNS hostname: {raw_host!r}")
    labels = dns.split(".")
    if not all(_DNS_LABEL_RE.match(label) for label in labels):
        raise ValueError(f"Invalid DNS hostname: {raw_host!r}")
    return dns, x509.DNSName(dns)


def _build_normalized_sans(hosts: list[str]) -> tuple[str, list[str], list[x509.GeneralName]]:
    ordered_labels: list[str] = []
    san_entries: list[x509.GeneralName] = []
    seen: set[str] = set()

    for candidate in [*hosts, "127.0.0.1", "localhost"]:
        cleaned = (candidate or "").strip()
        if not cleaned:
            continue
        label, san_obj = _parse_san_entry(cleaned)
        key = label.lower()
        if key in seen:
            continue
        seen.add(key)
        ordered_labels.append(label)
        san_entries.append(san_obj)

    primary_host = ordered_labels[0]
    return primary_host, ordered_labels, san_entries


def _generate_root_ca(ca_days: int) -> tuple[rsa.RSAPrivateKey, x509.Certificate]:
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "LocalPilot"),
            x509.NameAttribute(NameOID.COMMON_NAME, "LocalPilot Local CA"),
        ]
    )
    now = dt.datetime.now(dt.timezone.utc)
    ca_ski = x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key())
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(hours=1))
        .not_valid_after(now + dt.timedelta(days=ca_days))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(ca_ski, critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ca_ski),
            critical=False,
        )
        .sign(private_key=ca_key, algorithm=hashes.SHA256())
    )
    return ca_key, ca_cert


def init_tls_certificates(
    certs_dir: Path,
    hosts: list[str],
    *,
    force_ca: bool = False,
    ca_days: int = 3650,
    server_days: int = 820,
) -> dict[str, Any]:
    """Generate (or reuse) the LocalPilot local root CA and issue a LAN server certificate."""
    certs_dir = certs_dir.expanduser().resolve()
    certs_dir.mkdir(parents=True, exist_ok=True)

    primary_host, san_labels, san_entries = _build_normalized_sans(hosts)

    ca_cert_path = certs_dir / CA_CERT_FILENAME
    ca_key_path = certs_dir / CA_KEY_FILENAME
    server_cert_path = certs_dir / SERVER_CERT_FILENAME
    server_key_path = certs_dir / SERVER_KEY_FILENAME

    ca_reused = False
    if not force_ca and ca_cert_path.is_file() and ca_key_path.is_file():
        ca_cert = x509.load_pem_x509_certificate(ca_cert_path.read_bytes())
        loaded_key = serialization.load_pem_private_key(ca_key_path.read_bytes(), password=None)
        if not isinstance(loaded_key, rsa.RSAPrivateKey):
            raise ValueError("Existing CA private key is not RSA; re-run with --force-ca.")
        ca_key = loaded_key
        ca_reused = True
    else:
        ca_key, ca_cert = _generate_root_ca(ca_days)
        ca_key_pem = ca_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
        ca_cert_pem = ca_cert.public_bytes(serialization.Encoding.PEM)
        _write_private_key(ca_key_path, ca_key_pem)
        _write_public_cert(ca_cert_path, ca_cert_pem)

    try:
        ca_ski = ca_cert.extensions.get_extension_for_class(x509.SubjectKeyIdentifier).value
    except x509.ExtensionNotFound:
        ca_ski = x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key())

    server_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = dt.datetime.now(dt.timezone.utc)
    server_subject = x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "LocalPilot"),
            x509.NameAttribute(NameOID.COMMON_NAME, primary_host),
        ]
    )
    server_cert = (
        x509.CertificateBuilder()
        .subject_name(server_subject)
        .issuer_name(ca_cert.subject)
        .public_key(server_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(hours=1))
        .not_valid_after(now + dt.timedelta(days=server_days))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=True,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
            critical=False,
        )
        .add_extension(x509.SubjectAlternativeName(san_entries), critical=False)
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(server_key.public_key()),
            critical=False,
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ca_ski),
            critical=False,
        )
        .sign(private_key=ca_key, algorithm=hashes.SHA256())
    )

    server_key_pem = server_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.TraditionalOpenSSL,
        encryption_algorithm=serialization.NoEncryption(),
    )
    server_cert_pem = server_cert.public_bytes(serialization.Encoding.PEM)
    _write_private_key(server_key_path, server_key_pem)
    _write_public_cert(server_cert_path, server_cert_pem)

    return {
        "ca_cert": str(ca_cert_path),
        "ca_key": str(ca_key_path),
        "server_cert": str(server_cert_path),
        "server_key": str(server_key_path),
        "ca_reused": ca_reused,
        "primary_host": primary_host,
        "sans": san_labels,
        "ca_expires_at": ca_cert.not_valid_after_utc.isoformat(),
        "server_expires_at": server_cert.not_valid_after_utc.isoformat(),
        "ca_sha256": _format_fingerprint_sha256(ca_cert),
    }


def _describe_cert(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"exists": False, "path": str(path)}
    try:
        cert = x509.load_pem_x509_certificate(path.read_bytes())
        cn_attrs = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
        cn = cn_attrs[0].value if cn_attrs else ""
        sans: list[str] = []
        try:
            san_ext = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
            for item in san_ext:
                if isinstance(item, x509.IPAddress):
                    sans.append(str(item.value))
                elif isinstance(item, x509.DNSName):
                    sans.append(item.value)
        except x509.ExtensionNotFound:
            pass
        return {
            "exists": True,
            "path": str(path),
            "common_name": str(cn),
            "sans": sans,
            "not_valid_after": cert.not_valid_after_utc.isoformat(),
            "sha256": _format_fingerprint_sha256(cert),
        }
    except Exception as exc:
        return {"exists": True, "path": str(path), "error": str(exc).strip() or type(exc).__name__}


def inspect_tls_status(ca_cert_path: Path, server_cert_path: Path) -> dict[str, Any]:
    """Inspect existing CA and server certificate metadata."""
    return {
        "ca": _describe_cert(ca_cert_path.expanduser().resolve()),
        "server": _describe_cert(server_cert_path.expanduser().resolve()),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LocalPilot TLS certificate manager")
    sub = parser.add_subparsers(dest="command", required=True)

    init_p = sub.add_parser("init", help="Create/reuse local CA and issue server certificate")
    init_p.add_argument("--data-dir", required=True, help="LocalPilot DATA_DIR path")
    init_p.add_argument("--force-ca", action="store_true", help="Regenerate the root CA")
    init_p.add_argument("--json", action="store_true", help="Output JSON")
    init_p.add_argument("hosts", nargs="+", help="LAN IP(s) and/or DNS hostname(s)")

    status_p = sub.add_parser("status", help="Inspect TLS certificate status")
    status_p.add_argument("--ca-cert", required=True, help="CA cert path")
    status_p.add_argument("--server-cert", required=True, help="Server cert path")
    status_p.add_argument("--json", action="store_true", help="Output JSON")

    args = parser.parse_args(argv)
    if args.command == "init":
        certs_dir = Path(args.data_dir).expanduser().resolve() / "certs"
        try:
            info = init_tls_certificates(certs_dir, args.hosts, force_ca=args.force_ca)
        except Exception as exc:
            print(f"[tls] ERROR: {exc}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(info, ensure_ascii=False))
        else:
            print(f"CA cert     : {info['ca_cert']} ({'reused' if info['ca_reused'] else 'created'})")
            print(f"CA expires  : {info['ca_expires_at']}")
            print(f"CA SHA-256  : {info['ca_sha256']}")
            print(f"Server cert : {info['server_cert']}")
            print(f"Server SANs : {', '.join(info['sans'])}")
            print(f"Srv expires : {info['server_expires_at']}")
        return 0

    status_info = inspect_tls_status(Path(args.ca_cert), Path(args.server_cert))
    if args.json:
        print(json.dumps(status_info, ensure_ascii=False))
    else:
        for label in ("ca", "server"):
            entry = status_info[label]
            title = "Root CA" if label == "ca" else "Server Cert"
            if not entry.get("exists"):
                print(f"  {title:11s}: missing ({entry['path']})")
            elif entry.get("error"):
                print(f"  {title:11s}: invalid ({entry['error']})")
            else:
                extra = f", SANs={','.join(entry['sans'])}" if entry.get("sans") else ""
                print(
                    f"  {title:11s}: {entry['path']} (CN={entry['common_name']}, "
                    f"expires={entry['not_valid_after']}{extra})"
                )
                print(f"  {'SHA-256':11s}: {entry['sha256']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
