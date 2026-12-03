"""`kubesage bootstrap` (Argo CD and Flux objects) and opening pull requests through a forge's API."""
import json
from pathlib import Path

import httpx
import pytest
import yaml

from kubesage import bootstrap, cli, forge

ROOT = Path(__file__).resolve().parent.parent
REPO = "https://github.com/example/gitops.git"


def docs(text):
    return [d for d in yaml.safe_load_all(text) if d]


def test_argocd_one_application_per_namespace():
    out = docs(bootstrap.render("argocd", bootstrap.Options(repo_url=REPO, namespaces=["shop", "api"])))
    assert [(d["kind"], d["metadata"]["name"]) for d in out] == [("Application", "kubesage-shop"),
                                                                ("Application", "kubesage-api")]
    shop = out[0]["spec"]
    assert shop["source"] == {"repoURL": REPO, "targetRevision": "main", "path": "kubesage/shop"}
    assert shop["destination"]["namespace"] == "shop"
    # Server-side apply so a field Git gives up (spec.replicas, to KEDA) is released, not reset.
    assert "ServerSideApply=true" in shop["syncPolicy"]["syncOptions"]
    assert "automated" not in shop["syncPolicy"]  # a person clicks Sync unless asked otherwise
    auto = docs(bootstrap.render("argocd", bootstrap.Options(repo_url=REPO, namespaces=["shop"], auto_sync=True)))
    assert auto[0]["spec"]["syncPolicy"]["automated"] == {"prune": False, "selfHeal": True}


def test_argocd_applicationset_follows_every_overlay_directory():
    opts = bootstrap.Options(repo_url=REPO, path="clusters/prod/{namespace}/kubesage", appset=True, auto_sync=True,
                             prune=True)
    (appset,) = docs(bootstrap.render("argocd", opts))
    assert appset["kind"] == "ApplicationSet" and appset["spec"]["goTemplate"] is True
    assert appset["spec"]["generators"][0]["git"]["directories"] == [{"path": "clusters/prod/*/kubesage"}]
    template = appset["spec"]["template"]
    assert template["metadata"]["name"] == "kubesage-{{ index .path.segments 2 }}"
    assert template["spec"]["destination"]["namespace"] == "{{ index .path.segments 2 }}"
    assert template["spec"]["source"]["path"] == "{{ .path.path }}"
    assert template["spec"]["syncPolicy"]["automated"]["prune"] is True


def test_install_uses_the_chart_and_argocd_never_generates_the_token():
    values = {"timezone": "Europe/London", "namespaces": ["shop"]}
    argo = docs(bootstrap.render("argocd", bootstrap.Options(repo_url="", install=True, values=values)))
    (app,) = argo
    assert app["spec"]["source"]["path"] == "charts/kubesage"
    helm_values = app["spec"]["source"]["helm"]["valuesObject"]
    assert helm_values["secrets"] == {"create": False, "existingSecret": "kubesage-secrets"}
    assert "CreateNamespace=true" in app["spec"]["syncPolicy"]["syncOptions"]
    # Flux runs Helm itself, where the chart keeps a generated token across upgrades.
    flux = docs(bootstrap.render("flux", bootstrap.Options(repo_url="", install=True, values=values)))
    source, release = flux
    assert source["spec"]["ignore"].startswith("/*\n!/charts/kubesage/")
    assert release["kind"] == "HelmRelease" and release["spec"]["chart"]["spec"]["chart"] == "./charts/kubesage"
    assert release["spec"]["values"] == values and release["spec"]["targetNamespace"] == "kubesage"


def test_flux_source_and_kustomizations():
    out = docs(bootstrap.render("flux", bootstrap.Options(repo_url=REPO, namespaces=["shop", "api"],
                                                          secret_ref="gitops-auth", revision="prod")))
    source, shop, api = out
    assert source["kind"] == "GitRepository" and source["spec"]["ref"] == {"branch": "prod"}
    assert source["spec"]["secretRef"] == {"name": "gitops-auth"}
    assert shop["spec"]["path"] == "./kubesage/shop" and api["spec"]["path"] == "./kubesage/api"
    assert shop["spec"]["prune"] is True and shop["spec"]["wait"] is True
    assert shop["spec"]["sourceRef"] == {"kind": "GitRepository", "name": source["metadata"]["name"]}


@pytest.mark.parametrize("opts, message", [
    (bootstrap.Options(repo_url=REPO, path="kubesage/shop", namespaces=["a", "b"]), "needs {namespace}"),
    (bootstrap.Options(repo_url=REPO, path="kubesage/x-{namespace}", appset=True), "whole path segment"),
    (bootstrap.Options(repo_url="", namespaces=["a"]), "--repo-url is required"),
    (bootstrap.Options(repo_url=REPO), "nothing to print"),
    (bootstrap.Options(repo_url=REPO, namespaces=["n" * 60]), "longer than 63"),
])
def test_bootstrap_refuses_what_would_not_work(opts, message):
    with pytest.raises(bootstrap.BootstrapError, match=message):
        bootstrap.render("argocd", opts)


def test_bootstrap_cli_and_the_shipped_examples_match_the_generator(tmp_path, capsys):
    cli.main(["bootstrap", "flux", "--repo-url", REPO, "--namespaces", "demo"])
    assert docs(capsys.readouterr().out)[1]["kind"] == "Kustomization"
    # deploy/argocd and deploy/flux are this command's output, so they can't drift from it.
    for controller, args in (("argocd", ["--appset", "--path", "examples/gitops/kubesage/{namespace}"]),
                             ("flux", ["--namespaces", "demo", "--path", "examples/gitops/kubesage/{namespace}"])):
        out = tmp_path / f"{controller}.yaml"
        cli.main(["bootstrap", controller, "--repo-url", "https://github.com/manupawickramasinghe/kubesage",
                  *args, "-o", str(out)])
        shipped = ROOT / f"deploy/{controller}/rightsizing.yaml"
        assert out.read_text() == shipped.read_text(), f"regenerate {shipped} with the command in its header"


# ── forges ──────────────────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("url, host, path, provider, api", [
    ("git@github.com:me/gitops.git", "github.com", "me/gitops", "github", "https://api.github.com"),
    ("https://github.com/me/gitops", "github.com", "me/gitops", "github", "https://api.github.com"),
    ("https://github.acme.io/org/repo.git", "github.acme.io", "org/repo", "github", "https://github.acme.io/api/v3"),
    ("https://gitlab.com/group/sub/repo.git", "gitlab.com", "group/sub/repo", "gitlab", "https://gitlab.com/api/v4"),
    ("ssh://git@git.lan:2222/team/gitops.git", "git.lan", "team/gitops", "gitea", "https://git.lan/api/v1"),
    ("http://forgejo.lan:3000/me/repo", "forgejo.lan:3000", "me/repo", "gitea", "http://forgejo.lan:3000/api/v1"),
])
def test_remote_parsing_and_api_base(url, host, path, provider, api):
    remote = forge.parse_remote(url)
    assert (remote.host, remote.path) == (host, path)
    assert forge.provider_for(remote) == provider and forge.api_base(provider, remote) == api


@pytest.mark.parametrize("url, expect_path, auth_header, link", [
    ("git@github.com:me/gitops.git", "/repos/me/gitops/pulls", ("authorization", "Bearer tok"), "html_url"),
    ("https://gitlab.com/g/sub/repo.git", "/api/v4/projects/g%2Fsub%2Frepo/merge_requests", ("private-token", "tok"), "web_url"),
    ("https://codeberg.org/me/repo.git", "/api/v1/repos/me/repo/pulls", ("authorization", "token tok"), "html_url"),
])
def test_open_pull_request_on_each_forge(url, expect_path, auth_header, link):
    sent = []

    def handler(request):
        sent.append(request)
        return httpx.Response(201, json={link: "https://forge/pr/1"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    got = forge.open_pull_request(url, head="kubesage/rightsize-1", base="main", title="T", body="B", token="tok",
                                  client=client)
    assert got == "https://forge/pr/1"
    req = sent[0]
    assert req.method == "POST" and req.url.raw_path.decode().split("?")[0] == expect_path
    assert req.headers[auth_header[0]] == auth_header[1]
    body = json.loads(req.content)
    assert (body.get("head") or body.get("source_branch")) == "kubesage/rightsize-1"
    assert (body.get("base") or body.get("target_branch")) == "main"


def test_forge_errors_never_echo_the_token():
    def handler(request):
        return httpx.Response(422, text="bad token tok-secret-123 for repo")

    with pytest.raises(forge.ForgeError) as err:
        forge.open_pull_request("git@github.com:me/r.git", head="h", base="main", title="t", body="b",
                                token="tok-secret-123", client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert "tok-secret-123" not in str(err.value) and "422" in str(err.value)
    with pytest.raises(forge.ForgeError, match="needs a token"):
        forge.open_pull_request("git@github.com:me/r.git", head="h", base="main", title="t", body="b", token="")
    with pytest.raises(forge.ForgeError, match="unknown forge"):
        forge.provider_for(forge.parse_remote("git@x:a/b"), "bitbucket")


def test_install_from_the_published_oci_chart():
    flux = docs(bootstrap.render("flux", bootstrap.Options(repo_url="", install=True, chart_source="oci",
                                                           chart_version="0.2.x")))
    source, release = flux
    assert source["kind"] == "OCIRepository" and source["spec"]["url"] == bootstrap.CHART_OCI
    assert source["spec"]["ref"] == {"semver": "0.2.x"}
    assert release["spec"]["chartRef"] == {"kind": "OCIRepository", "name": "kubesage"} and "chart" not in release["spec"]
    repo, app = docs(bootstrap.render("argocd", bootstrap.Options(repo_url="", install=True, chart_source="oci")))
    assert repo["kind"] == "Secret" and repo["metadata"]["labels"]["argocd.argoproj.io/secret-type"] == "repository"
    assert repo["stringData"] == {"type": "helm", "name": "kubesage-charts", "url": "ghcr.io/manupawickramasinghe/charts",
                                  "enableOCI": "true"}
    src = app["spec"]["source"]
    assert (src["repoURL"], src["chart"], src["targetRevision"]) == ("ghcr.io/manupawickramasinghe/charts", "kubesage", "*")


def test_git_sources_allow_a_slow_clone():
    out = docs(bootstrap.render("flux", bootstrap.Options(repo_url=REPO, namespaces=["shop"], install=True)))
    timeouts = {d["metadata"]["name"]: d["spec"]["timeout"] for d in out if d["kind"] == "GitRepository"}
    assert timeouts == {"kubesage": "5m", "kubesage-gitops": "3m"}
