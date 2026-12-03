"""Reaching authenticated, multi-tenant and TLS metrics endpoints; the ring and exporter safety switches."""
import base64
import functools
import os

import httpx
import pytest

from kubesage import kubestats, ring
from kubesage.metrics import client as prom

ENV = ("KUBESAGE_PROM_BEARER_TOKEN", "KUBESAGE_PROM_BEARER_TOKEN_FILE", "KUBESAGE_PROM_BASIC_AUTH_USER",
       "KUBESAGE_PROM_BASIC_AUTH_PASSWORD", "KUBESAGE_PROM_BASIC_AUTH_PASSWORD_FILE", "KUBESAGE_PROM_HEADERS",
       "KUBESAGE_PROM_CA_FILE", "KUBESAGE_PROM_CERT_FILE", "KUBESAGE_PROM_KEY_FILE",
       "KUBESAGE_PROM_INSECURE_SKIP_VERIFY")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ENV:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def seen(monkeypatch):
    """Every request PromClient sends, answered with an empty Prometheus result."""
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"status": "success", "data": {"resultType": "vector", "result": []}})

    monkeypatch.setattr(prom.httpx, "Client", functools.partial(httpx.Client, transport=httpx.MockTransport(handler)))
    return requests


def test_no_settings_sends_no_credentials(seen):
    prom.PromClient("http://prom:9090", journal=False).query("up")
    assert "authorization" not in seen[0].headers
    assert seen[0].url.path == "/api/v1/query" and prom.describe() == []


def test_bearer_token_file_is_reread_so_a_rotated_token_is_used(seen, monkeypatch, tmp_path):
    token = tmp_path / "token"
    token.write_text("first\n")
    monkeypatch.setenv("KUBESAGE_PROM_BEARER_TOKEN_FILE", str(token))
    client = prom.PromClient("https://thanos:9091", journal=False)
    client.query("up")
    token.write_text("second")
    client.query("up")
    assert [r.headers["authorization"] for r in seen] == ["Bearer first", "Bearer second"]
    assert prom.describe() == [f"bearer token from {token}"]


def test_basic_auth_and_tenant_headers(seen, monkeypatch, tmp_path):
    (tmp_path / "pw").write_text("s3cret")
    monkeypatch.setenv("KUBESAGE_PROM_BASIC_AUTH_USER", "kubesage")
    monkeypatch.setenv("KUBESAGE_PROM_BASIC_AUTH_PASSWORD_FILE", str(tmp_path / "pw"))
    monkeypatch.setenv("KUBESAGE_PROM_HEADERS", "X-Scope-OrgID=team-a, X-Extra = 1\nX-Third=a=b")
    prom.PromClient("https://mimir/prometheus", journal=False).query_range("up", 0, 60, 30)
    req = seen[0]
    assert req.headers["authorization"] == "Basic " + base64.b64encode(b"kubesage:s3cret").decode()
    assert (req.headers["x-scope-orgid"], req.headers["x-extra"], req.headers["x-third"]) == ("team-a", "1", "a=b")
    assert req.url.path == "/prometheus/api/v1/query_range"
    assert prom.describe() == ["basic auth as kubesage", "headers X-Extra, X-Scope-OrgID, X-Third"]


def test_a_bad_setting_surfaces_as_a_query_error_not_a_crash(seen, monkeypatch):
    monkeypatch.setenv("KUBESAGE_PROM_HEADERS", "no-equals-sign")
    client = prom.PromClient("http://prom:9090", journal=False)  # constructing must not raise
    with pytest.raises(prom.PromError, match="is not Name=value"):
        client.query("up")
    assert not seen
    monkeypatch.setenv("KUBESAGE_PROM_HEADERS", "")
    monkeypatch.setenv("KUBESAGE_PROM_BEARER_TOKEN_FILE", "/nonexistent/token")
    with pytest.raises(prom.PromError, match="KUBESAGE_PROM_BEARER_TOKEN_FILE"):
        prom.PromClient("http://prom:9090", journal=False).query("up")


def test_tls_settings(monkeypatch, tmp_path):
    assert prom.tls_verify() is True
    monkeypatch.setenv("KUBESAGE_PROM_INSECURE_SKIP_VERIFY", "true")
    assert prom.tls_verify() is False and "TLS verification OFF" in prom.describe()
    monkeypatch.delenv("KUBESAGE_PROM_INSECURE_SKIP_VERIFY")
    (tmp_path / "ca.crt").write_text("not a certificate")
    monkeypatch.setenv("KUBESAGE_PROM_CA_FILE", str(tmp_path / "ca.crt"))
    with pytest.raises(prom.ConnectionSettingsError, match="TLS settings"):
        prom.tls_verify()


def test_ring_never_outgrows_its_filesystem(tmp_path, monkeypatch):
    free = 64 << 20  # a container's /dev/shm
    monkeypatch.setattr(os, "statvfs", lambda path: type("st", (), {"f_bavail": free // 4096, "f_frsize": 4096})())
    r = ring.Ring(tmp_path / "ring", size_mb=500)
    assert r.nseg * r.segsize <= free // 2
    r.write("test", "hello")
    assert [rec.text for rec in r.read()[0]] == ["hello"]
    r.close()


def test_kubestats_switch(monkeypatch):
    monkeypatch.setenv("KUBESAGE_KUBESTATS", "off")
    assert not kubestats.enabled() and kubestats.start("http://vm:8428") is None
    monkeypatch.setenv("KUBESAGE_KUBESTATS", "on")
    assert kubestats.enabled()
