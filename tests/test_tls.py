import os
import ssl
from unittest.mock import Mock

import pytest

from eegdb_client import tls
from eegdb_client.backends import query_for
from eegdb_client.transfer.tasks import _session
from eegdb_client.transport.tcp_client import EEGDBTCPClient


def test_local_discovery_is_scoped_to_host_port_and_user(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.delenv("EEGDB_CA_FILE", raising=False)
    ca = tmp_path / ".eegdb" / "tls" / "localhost-8080.crt"
    ca.parent.mkdir(parents=True)
    ca.write_text("dummy")
    ca.chmod(0o600)
    for target in (ca.parent, ca.parent.parent):
        target.chmod(0o700)
    ctx = Mock()
    monkeypatch.setattr(ssl, "create_default_context", Mock(return_value=ctx))
    tls.https_context("https://localhost:8080", True)
    ctx.load_verify_locations.assert_called_once_with(cafile=str(ca))
    ctx.reset_mock()
    tls.tls_context("127.0.0.1", 8081, True)
    tls.tls_context("other.example", 8080, True)
    tls.tls_context("localhost.example", 8080, True)
    ctx.load_verify_locations.assert_not_called()
    if os.name == "posix":
        ca.chmod(0o666)
        assert tls._local_ca("::1", 8080) is None


def test_explicit_ca_applies_to_tcp_http_and_workers(monkeypatch):
    monkeypatch.setenv("EEGDB_CA_FILE", "env.pem")
    create = Mock()
    monkeypatch.setattr(ssl, "create_default_context", create)
    client = EEGDBTCPClient("example.test", 8081, ca_file="client.pem")
    assert _session(client).ca_file == "client.pem"
    query_for(client)._ssl_context()
    create.assert_called_once_with(cafile="client.pem")
    tls.tls_context("example.test", 8081, True)
    create.assert_called_with(cafile="env.pem")
    with pytest.raises(ValueError):
        tls.tls_context("localhost", 8081, False, "root.pem")


def test_missing_ca_fails_closed(monkeypatch, tmp_path):
    monkeypatch.delenv("EEGDB_CA_FILE", raising=False)
    with pytest.raises(FileNotFoundError):
        tls.tls_context("localhost", 8081, True, str(tmp_path / "missing.pem"))
    context = tls.tls_context("example.test", 8081, True)
    assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED


def test_default_https_endpoint_matches_tcp_host():
    assert tls.default_https_url("db.lan") == "https://db.lan:8080"
    assert tls.default_https_url("::1") == "https://[::1]:8080"
