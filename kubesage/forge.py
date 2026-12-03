"""Open a pull request (a merge request on GitLab) through the forge's REST API.

`kubesage gitops --open-pr` uses this when KUBESAGE_GIT_TOKEN is set or the `gh` CLI isn't installed: the
in-cluster CronJob has a token and no gh, and GitLab, Gitea and Forgejo have no gh at all. The provider is read
from the remote's host (github.com, gitlab.*, anything else is taken for Gitea/Forgejo), or set it with
KUBESAGE_GIT_PROVIDER=github|gitlab|gitea, and KUBESAGE_GIT_API_URL for a self-hosted API base.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from urllib.parse import quote, urlparse

import httpx

PROVIDERS = ("github", "gitlab", "gitea")


class ForgeError(RuntimeError):
    pass


@dataclass(frozen=True)
class Remote:
    host: str  # with a port when the URL had one
    path: str  # owner/repo, or group/subgroup/repo on GitLab
    scheme: str = "https"  # http only when the remote itself was plain http (a lab Gitea)

    @property
    def hostname(self) -> str:
        return self.host.split(":", 1)[0]


def parse_remote(url: str) -> Remote:
    """git@host:owner/repo.git, ssh://git@host:2222/owner/repo.git and https://host/owner/repo(.git)."""
    url = url.strip()
    scp = re.fullmatch(r"(?:[^@/]+@)?([^:/]+):(?!//)(.+)", url)
    if scp and "://" not in url:
        host, path = scp.group(1), scp.group(2)
    else:
        parsed = urlparse(url)
        if not parsed.hostname or not parsed.path.strip("/"):
            raise ForgeError(f"can't tell the host and repository from the remote {url!r}")
        web = parsed.scheme in ("http", "https")
        host, path = parsed.hostname + (f":{parsed.port}" if parsed.port and web else ""), parsed.path
        if parsed.scheme == "http":
            path = path.strip("/").removesuffix(".git")
            if path.count("/") < 1:
                raise ForgeError(f"the remote {url!r} doesn't name owner/repository")
            return Remote(host=host, path=path, scheme="http")
    path = path.strip("/").removesuffix(".git")
    if path.count("/") < 1:
        raise ForgeError(f"the remote {url!r} doesn't name owner/repository")
    return Remote(host=host, path=path)


def provider_for(remote: Remote, explicit: str | None = None) -> str:
    explicit = (explicit or "").strip().lower()
    if explicit:
        if explicit not in PROVIDERS:
            raise ForgeError(f"unknown forge {explicit!r}; one of {', '.join(PROVIDERS)}")
        return explicit
    host = remote.hostname.lower()
    if host == "github.com" or host.endswith(".github.com") or host.startswith("github."):
        return "github"
    if host == "gitlab.com" or host.startswith("gitlab."):
        return "gitlab"
    return "gitea"


def api_base(provider: str, remote: Remote, explicit: str | None = None) -> str:
    if explicit:
        return explicit.rstrip("/")
    if provider == "github" and remote.hostname == "github.com":
        return "https://api.github.com"
    # Self-hosted: the API lives on the web host. An ssh remote's port is ssh's, so only an http(s) one keeps it.
    host = remote.host if remote.scheme == "http" or ":" not in remote.host else remote.hostname
    suffix = {"github": "api/v3", "gitlab": "api/v4", "gitea": "api/v1"}[provider]
    return f"{remote.scheme}://{host}/{suffix}"


def open_pull_request(remote_url: str, *, head: str, base: str, title: str, body: str, token: str,
                      provider: str | None = None, api_url: str | None = None,
                      client: httpx.Client | None = None) -> str:
    """Create the pull request and return its web URL."""
    if not token:
        raise ForgeError("opening a pull request through the API needs a token: set KUBESAGE_GIT_TOKEN")
    remote = parse_remote(remote_url)
    kind = provider_for(remote, provider)
    base_url = api_base(kind, remote, api_url)
    if kind == "github":
        owner_repo = remote.path
        method_url = f"{base_url}/repos/{owner_repo}/pulls"
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                   "X-GitHub-Api-Version": "2022-11-28"}
        payload = {"title": title, "head": head, "base": base, "body": body}
        link = "html_url"
    elif kind == "gitlab":
        method_url = f"{base_url}/projects/{quote(remote.path, safe='')}/merge_requests"
        headers = {"PRIVATE-TOKEN": token}
        payload = {"title": title, "source_branch": head, "target_branch": base, "description": body,
                   "remove_source_branch": True}
        link = "web_url"
    else:
        method_url = f"{base_url}/repos/{remote.path}/pulls"
        headers = {"Authorization": f"token {token}"}
        payload = {"title": title, "head": head, "base": base, "body": body}
        link = "html_url"
    own = client is None
    client = client or httpx.Client(timeout=30)
    try:
        resp = client.post(method_url, json=payload, headers=headers)
    except httpx.HTTPError as exc:
        raise ForgeError(f"{kind} API {method_url}: {exc}") from exc
    finally:
        if own:
            client.close()
    if resp.status_code >= 300:
        detail = resp.text[:300].replace(token, "[redacted]")
        raise ForgeError(f"{kind} API answered {resp.status_code} for {method_url}: {detail}")
    try:
        return resp.json()[link]
    except (ValueError, KeyError) as exc:
        raise ForgeError(f"{kind} API created the pull request but sent no {link}") from exc


def from_env(remote_url: str, *, head: str, base: str, title: str, body: str) -> str:
    return open_pull_request(remote_url, head=head, base=base, title=title, body=body,
                             token=os.environ.get("KUBESAGE_GIT_TOKEN", "").strip(),
                             provider=os.environ.get("KUBESAGE_GIT_PROVIDER"),
                             api_url=os.environ.get("KUBESAGE_GIT_API_URL") or None)
