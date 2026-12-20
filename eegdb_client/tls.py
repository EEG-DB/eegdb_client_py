"""TLS policy shared by HTTPS and the Protobuf connection."""
from __future__ import annotations

import os
from pathlib import Path
import ssl
import stat
from urllib.parse import urlsplit


def default_https_url(host: str) -> str:
    authority = f"[{host}]" if ":" in host else host
    return f"https://{authority}:8080"


def _local_ca(host: str, port: int) -> Path | None:
    # Only a literal local endpoint may use the per-user discovery directory.
    # Do not search the working directory or fetch certificates over the network.
    if host.lower() not in {"localhost", "127.0.0.1", "::1"}:
        return None
    try:
        root = Path.home() / ".eegdb"
        path = root / "tls" / f"localhost-{int(port)}.crt"
        for entry in (root, path.parent, path):
            info = entry.lstat()
            if stat.S_ISLNK(info.st_mode):
                return None
            if os.name == "posix" and (info.st_uid != os.geteuid() or info.st_mode & 0o022):
                return None
        return path if stat.S_ISREG(info.st_mode) else None
    except (OSError, RuntimeError):
        return None


def tls_context(host: str, port: int, verify: bool, ca_file: str | None = None) -> ssl.SSLContext:
    if not verify:
        if ca_file:
            raise ValueError("Cannot combine ca_file with disabled TLS verification")
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        return context

    ca = ca_file or os.environ.get("EEGDB_CA_FILE")
    if ca:
        return ssl.create_default_context(cafile=str(Path(ca).expanduser()))
    context = ssl.create_default_context()
    local = _local_ca(host, port)
    if local is not None and not os.environ.get("SSL_CERT_FILE"):
        context.load_verify_locations(cafile=str(local))
    return context


def https_context(url: str, verify: bool, ca_file: str | None = None) -> ssl.SSLContext:
    endpoint = urlsplit(url)
    return tls_context(endpoint.hostname or "", endpoint.port or 443, verify, ca_file)
