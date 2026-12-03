"""`kubesage bootstrap argocd|flux`: the controller objects that install KubeSage and apply its overlays.

KubeSage writes right-sizing as kustomize overlays in your GitOps repo (`kubesage gitops`, or the in-cluster
CronJob). Something has to apply them once a person merges: this prints what Argo CD or Flux needs for that, and,
with --install, for installing KubeSage itself from its Helm chart. It only prints YAML; review it, commit it to
the repo your controller already watches, or `kubectl apply -f -` it.

Overlays include their base, so an overlay's Application or Kustomization *replaces* the one that applied the
base until now: point the existing one at the overlay path instead of adding a second owner of the same objects.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from kubesage import yamlutil

CHART_REPO = "https://github.com/manupawickramasinghe/kubesage"
CHART_PATH = "charts/kubesage"
IN_CLUSTER = "https://kubernetes.default.svc"
PART_OF = {"app.kubernetes.io/part-of": "kubesage"}


class BootstrapError(ValueError):
    pass


@dataclass
class Options:
    repo_url: str  # the GitOps repo the overlays are committed to
    revision: str = "main"
    path: str = "kubesage/{namespace}"
    namespaces: list[str] = field(default_factory=list)
    name_prefix: str = "kubesage-"
    # Argo CD
    argocd_namespace: str = "argocd"
    project: str = "default"
    destination: str = IN_CLUSTER
    auto_sync: bool = False
    appset: bool = False
    # Flux
    flux_namespace: str = "flux-system"
    secret_ref: str = ""
    interval: str = "5m"
    # both
    prune: bool | None = None  # None: the controller's convention (Argo CD off, Flux on)
    install: bool = False
    chart_repo: str = CHART_REPO
    chart_revision: str = "main"
    install_namespace: str = "kubesage"
    values: dict = field(default_factory=dict)


def _check(opts: Options) -> None:
    if not opts.repo_url and (opts.appset or opts.namespaces):
        raise BootstrapError("--repo-url is required: the GitOps repo `kubesage gitops` commits to")
    if "{namespace}" not in opts.path and (len(opts.namespaces) > 1 or opts.appset):
        raise BootstrapError("--path needs {namespace} for more than one namespace, e.g. kubesage/{namespace}")
    if opts.appset and opts.path.count("{namespace}") != 1:
        raise BootstrapError("--appset needs exactly one {namespace} in --path")
    if opts.appset and any(part != "{namespace}" and "{namespace}" in part for part in opts.path.split("/")):
        raise BootstrapError("--appset needs {namespace} to be a whole path segment, e.g. kubesage/{namespace}")


def _name(opts: Options, namespace: str) -> str:
    name = f"{opts.name_prefix}{namespace}"
    if len(name) > 63:
        raise BootstrapError(f"{name!r} is longer than 63 characters; pass a shorter --name-prefix")
    return name


def _argocd_sync(opts: Options, *, create_namespace: bool = False) -> dict:
    options = ["ServerSideApply=true", "ApplyOutOfSyncOnly=true"]
    if create_namespace:
        options.append("CreateNamespace=true")
    policy: dict = {"syncOptions": options}
    if opts.auto_sync:
        policy["automated"] = {"prune": bool(opts.prune), "selfHeal": True}
    return policy


def _argocd_app(opts: Options, namespace: str) -> dict:
    return {
        "apiVersion": "argoproj.io/v1alpha1", "kind": "Application",
        "metadata": {"name": _name(opts, namespace), "namespace": opts.argocd_namespace, "labels": dict(PART_OF)},
        "spec": {
            "project": opts.project,
            "source": {"repoURL": opts.repo_url, "targetRevision": opts.revision,
                       "path": opts.path.format(namespace=namespace)},
            "destination": {"server": opts.destination, "namespace": namespace},
            "syncPolicy": _argocd_sync(opts)}}


def _argocd_appset(opts: Options) -> dict:
    segments = opts.path.strip("/").split("/")
    index = segments.index("{namespace}")
    glob = "/".join("*" if s == "{namespace}" else s for s in segments)
    ns = "{{ index .path.segments %d }}" % index
    return {
        "apiVersion": "argoproj.io/v1alpha1", "kind": "ApplicationSet",
        "metadata": {"name": f"{opts.name_prefix}rightsizing", "namespace": opts.argocd_namespace,
                     "labels": dict(PART_OF)},
        "spec": {
            "goTemplate": True, "goTemplateOptions": ["missingkey=error"],
            # Every overlay directory KubeSage has committed becomes an Application, so a namespace added to
            # the analysis later needs no change here.
            "generators": [{"git": {"repoURL": opts.repo_url, "revision": opts.revision,
                                    "directories": [{"path": glob}]}}],
            "template": {
                "metadata": {"name": f"{opts.name_prefix}{ns}", "labels": dict(PART_OF)},
                "spec": {"project": opts.project,
                         "source": {"repoURL": opts.repo_url, "targetRevision": opts.revision, "path": "{{ .path.path }}"},
                         "destination": {"server": opts.destination, "namespace": ns},
                         "syncPolicy": _argocd_sync(opts)}}}}


def _install_values(opts: Options, controller: str) -> dict:
    values = dict(opts.values)
    if controller == "argocd":
        secrets = dict(values.get("secrets") or {})
        if not secrets.get("existingSecret") and not secrets.get("apiToken"):
            # Argo CD renders without cluster access, so a generated token would change on every refresh.
            secrets.update({"create": False, "existingSecret": "kubesage-secrets"})
        values["secrets"] = secrets
    return values


def _argocd_install(opts: Options) -> dict:
    helm: dict = {"releaseName": "kubesage"}
    values = _install_values(opts, "argocd")
    if values:
        helm["valuesObject"] = values
    return {
        "apiVersion": "argoproj.io/v1alpha1", "kind": "Application",
        "metadata": {"name": "kubesage", "namespace": opts.argocd_namespace, "labels": dict(PART_OF)},
        "spec": {
            "project": opts.project,
            "source": {"repoURL": opts.chart_repo, "targetRevision": opts.chart_revision, "path": CHART_PATH,
                       "helm": helm},
            "destination": {"server": opts.destination, "namespace": opts.install_namespace},
            "syncPolicy": {"automated": {"prune": True, "selfHeal": True},
                           "syncOptions": ["CreateNamespace=true", "ServerSideApply=true"]}}}


def _flux_source(name: str, opts: Options, url: str, revision: str, *, ignore: str | None = None,
                 secret: str = "", interval: str = "1m") -> dict:
    spec: dict = {"interval": interval, "url": url, "ref": {"branch": revision}}
    if secret:
        spec["secretRef"] = {"name": secret}
    if ignore:
        spec["ignore"] = ignore
    return {"apiVersion": "source.toolkit.fluxcd.io/v1", "kind": "GitRepository",
            "metadata": {"name": name, "namespace": opts.flux_namespace, "labels": dict(PART_OF)}, "spec": spec}


def _flux_kustomization(opts: Options, namespace: str, source: str) -> dict:
    return {
        "apiVersion": "kustomize.toolkit.fluxcd.io/v1", "kind": "Kustomization",
        "metadata": {"name": _name(opts, namespace), "namespace": opts.flux_namespace, "labels": dict(PART_OF)},
        "spec": {"interval": opts.interval, "retryInterval": "1m", "timeout": "5m",
                 "path": "./" + opts.path.format(namespace=namespace).strip("/"),
                 "prune": True if opts.prune is None else opts.prune, "wait": True,
                 "sourceRef": {"kind": "GitRepository", "name": source}}}


def _flux_install(opts: Options) -> list[dict]:
    source = _flux_source("kubesage", opts, opts.chart_repo, opts.chart_revision, interval="1h",
                          ignore="/*\n!/charts/kubesage/\n")
    release: dict = {
        "apiVersion": "helm.toolkit.fluxcd.io/v2", "kind": "HelmRelease",
        "metadata": {"name": "kubesage", "namespace": opts.flux_namespace, "labels": dict(PART_OF)},
        "spec": {"interval": "30m", "releaseName": "kubesage", "targetNamespace": opts.install_namespace,
                 "chart": {"spec": {"chart": "./" + CHART_PATH, "reconcileStrategy": "Revision",
                                    "sourceRef": {"kind": "GitRepository", "name": "kubesage"}}},
                 "install": {"createNamespace": True, "remediation": {"retries": 3}},
                 "upgrade": {"remediation": {"retries": 3}}}}
    if values := _install_values(opts, "flux"):
        release["spec"]["values"] = values
    return [source, release]


def argocd(opts: Options) -> list[dict]:
    _check(opts)
    docs = [_argocd_install(opts)] if opts.install else []
    if opts.appset:
        docs.append(_argocd_appset(opts))
    else:
        docs += [_argocd_app(opts, ns) for ns in opts.namespaces]
    if not docs:
        raise BootstrapError("nothing to print: name --namespaces (or KUBESAGE_NAMESPACE), --appset, or --install")
    return docs


def flux(opts: Options) -> list[dict]:
    _check(opts)
    docs = _flux_install(opts) if opts.install else []
    if opts.namespaces:
        source = f"{opts.name_prefix}gitops"
        docs.append(_flux_source(source, opts, opts.repo_url, opts.revision, secret=opts.secret_ref))
        docs += [_flux_kustomization(opts, ns, source) for ns in opts.namespaces]
    if not docs:
        raise BootstrapError("nothing to print: name --namespaces (or KUBESAGE_NAMESPACE), or --install")
    return docs


HEADER = {
    "argocd": """# Generated by `kubesage bootstrap argocd`. Review, then commit it where Argo CD looks (app of apps) or
# `kubectl apply -f` it. Each overlay includes its base: point your existing Application at the overlay path
# instead of keeping a second one on the base. ServerSideApply keeps KEDA's replica counts intact; see the
# REPORT.md of a KubeSage branch for the one-time replica hand-over before merging.
""",
    "flux": """# Generated by `kubesage bootstrap flux`. Review, then commit it where Flux looks or `kubectl apply -f` it.
# Each overlay includes its base: point your existing Kustomization at the overlay path instead of keeping a
# second one on the base. See the REPORT.md of a KubeSage branch for the one-time replica hand-over.
""",
}


def render(controller: str, opts: Options) -> str:
    docs = argocd(opts) if controller == "argocd" else flux(opts)
    return HEADER[controller] + "---\n".join(yamlutil.dump(d) for d in docs)
