"""Minimal Prometheus HTTP API client. Works against Prometheus and VictoriaMetrics alike, and against the
managed and multi-tenant ones (Thanos, Mimir, Cortex, Grafana Cloud, OpenShift monitoring) through the
connection settings below. They come from the environment so the CLI, the web UI, the agent team and the
in-cluster CronJob all reach the same database the same way:

  KUBESAGE_PROM_BEARER_TOKEN       a bearer token
  KUBESAGE_PROM_BEARER_TOKEN_FILE  a file holding one, re-read on every request (a projected ServiceAccount
                                   token rotates under a long-running pod)
  KUBESAGE_PROM_BASIC_AUTH_USER    basic auth, with KUBESAGE_PROM_BASIC_AUTH_PASSWORD
                                   or KUBESAGE_PROM_BASIC_AUTH_PASSWORD_FILE
  KUBESAGE_PROM_HEADERS            extra headers, `Name=value` pairs separated by commas or newlines,
                                   e.g. X-Scope-OrgID=team-a for a Mimir/Cortex tenant
  KUBESAGE_PROM_CA_FILE            a CA bundle to trust, for a private certificate authority
  KUBESAGE_PROM_CERT_FILE          a client certificate (mutual TLS), with KUBESAGE_PROM_KEY_FILE
  KUBESAGE_PROM_INSECURE_SKIP_VERIFY=true   skip certificate checks (a lab only)

Secrets never reach the run's trace.json: it records the URL and the query, not the headers.
"""
from __future__ import annotations

import base64
import os
import ssl
import time
from pathlib import Path

import httpx

from kubesage.journal import log

TRUE = {"1", "true", "yes", "on"}


class ConnectionSettingsError(ValueError):
    pass


def _env(name: str) -> str:
    return os.environ.get(name, "").strip()


def _secret(name: str) -> str:
    """NAME, or the contents of the file NAME_FILE names."""
    if value := _env(name):
        return value
    if path := _env(f"{name}_FILE"):
        try:
            return Path(path).read_text().strip()
        except OSError as exc:
            raise ConnectionSettingsError(f"{name}_FILE={path}: {exc.strerror or exc}") from exc
    return ""


def extra_headers() -> dict[str, str]:
    headers = {}
    for line in _env("KUBESAGE_PROM_HEADERS").splitlines():
        for pair in line.split(","):
            if not pair.strip():
                continue
            name, sep, value = pair.partition("=")
            if not sep or not name.strip():
                raise ConnectionSettingsError(f"KUBESAGE_PROM_HEADERS: {pair.strip()!r} is not Name=value")
            headers[name.strip()] = value.strip()
    return headers


class _EnvAuth(httpx.Auth):
    """Bearer token or basic auth from the environment, resolved per request so a rotated token file is
    picked up without a restart."""

    def auth_flow(self, request: httpx.Request):
        if token := _secret("KUBESAGE_PROM_BEARER_TOKEN"):
            request.headers["Authorization"] = f"Bearer {token}"
        elif user := _env("KUBESAGE_PROM_BASIC_AUTH_USER"):
            pair = f"{user}:{_secret('KUBESAGE_PROM_BASIC_AUTH_PASSWORD')}".encode()
            request.headers["Authorization"] = "Basic " + base64.b64encode(pair).decode()
        yield request


def tls_verify() -> ssl.SSLContext | bool:
    if _env("KUBESAGE_PROM_INSECURE_SKIP_VERIFY").lower() in TRUE:
        return False
    ca, cert, key = _env("KUBESAGE_PROM_CA_FILE"), _env("KUBESAGE_PROM_CERT_FILE"), _env("KUBESAGE_PROM_KEY_FILE")
    if not (ca or cert):
        return True
    try:
        ctx = ssl.create_default_context(cafile=ca or None)
        if cert:
            ctx.load_cert_chain(cert, key or None)
    except (OSError, ssl.SSLError) as exc:
        raise ConnectionSettingsError(f"TLS settings (KUBESAGE_PROM_CA_FILE/CERT_FILE/KEY_FILE): {exc}") from exc
    return ctx


def http_client(base_url: str, timeout: float) -> httpx.Client:
    """An httpx client for the metrics database with the connection settings above applied."""
    return httpx.Client(base_url=base_url.rstrip("/"), timeout=timeout, headers=extra_headers(), auth=_EnvAuth(),
                        verify=tls_verify())


def describe() -> list[str]:
    """Which connection settings are in force, without their values: for `kubesage doctor`."""
    out = []
    if _env("KUBESAGE_PROM_BEARER_TOKEN"):
        out.append("bearer token")
    elif _env("KUBESAGE_PROM_BEARER_TOKEN_FILE"):
        out.append(f"bearer token from {_env('KUBESAGE_PROM_BEARER_TOKEN_FILE')}")
    elif _env("KUBESAGE_PROM_BASIC_AUTH_USER"):
        out.append(f"basic auth as {_env('KUBESAGE_PROM_BASIC_AUTH_USER')}")
    if headers := extra_headers():
        out.append("headers " + ", ".join(sorted(headers)))
    if _env("KUBESAGE_PROM_INSECURE_SKIP_VERIFY").lower() in TRUE:
        out.append("TLS verification OFF")
    elif _env("KUBESAGE_PROM_CA_FILE"):
        out.append(f"CA {_env('KUBESAGE_PROM_CA_FILE')}")
    if _env("KUBESAGE_PROM_CERT_FILE"):
        out.append("client certificate")
    return out


class PromError(RuntimeError):
    pass


class PromClient:
    def __init__(self, base_url: str, timeout: float = 60.0, *, journal: bool = True):
        self.base_url = base_url.rstrip("/")
        self.journal = journal  # off for status polls and shell queries, which are recorded elsewhere or are noise
        try:
            self._http, self._settings_error = http_client(self.base_url, timeout), None
        except ConnectionSettingsError as exc:  # reported on the first query, where callers expect PromError
            self._http, self._settings_error = None, exc
        self.calls: list[dict] = []  # every request as sent, for the run's trace.json

    def _get(self, path: str, params: dict) -> list[dict]:
        started = time.perf_counter()
        call = {"kind": "promql", "stage": 1, "request": {"method": "GET", "url": self.base_url + path, "params": params}}
        self.calls.append(call)
        try:
            if self._settings_error is not None:
                raise self._settings_error
            resp = self._http.get(path, params=params)
            resp.raise_for_status()
        except (httpx.HTTPError, ConnectionSettingsError) as exc:
            call["response"] = {"error": str(exc)}
            raise PromError(f"{path} failed: {exc}") from exc
        finally:
            call["latency_ms"] = int((time.perf_counter() - started) * 1000)
        body = resp.json()
        if body.get("status") != "success":
            call["response"] = {"status": resp.status_code, "error": body.get("error", str(body))}
            raise PromError(body.get("error", str(body)))
        result = body["data"]["result"]
        sample = result[0] if result else None
        call["response"] = {"status": resp.status_code, "series": len(result), "first_series": sample and {
            "metric": sample.get("metric"), "values": (sample.get("values") or [sample.get("value")])[:3]}}
        if self.journal:
            log("promql", f"{path.rsplit('/', 1)[-1]} {params['query'][:90]} -> {len(result)} series in {call['latency_ms']} ms",
                stage=1)
        return result

    def query(self, promql: str, at: float | None = None) -> list[dict]:
        params = {"query": promql}
        if at is not None:
            params["time"] = at
        return self._get("/api/v1/query", params)

    def query_range(self, promql: str, start: float, end: float, step: int) -> list[dict]:
        return self._get("/api/v1/query_range", {"query": promql, "start": start, "end": end, "step": step})
