"""`kubesage doctor`: is this machine (or pod) ready to run KubeSage against this cluster?

Every check says what it found and, when something is missing, the one thing to do about it. Nothing is written
anywhere and no model is called. Exit status 1 means at least one check failed: a pipeline, an init container or
a person can stop there instead of finding out halfway through an analysis.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import time
from dataclasses import asdict, dataclass
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from kubesage import config
from kubesage.metrics import client as prom

OK, WARN, FAIL, SKIP = "ok", "warn", "fail", "skip"

# What the analysis reads, and what goes wrong without it. Required series stop right-sizing outright; the rest
# make an answer weaker or a view empty.
REQUIRED = {
    "container_cpu_usage_seconds_total": "CPU usage per container (cAdvisor, scraped from every kubelet)",
    "container_memory_working_set_bytes": "memory per container (cAdvisor)",
    "kube_pod_container_resource_requests": "requests per container (kube-state-metrics)",
}
RECOMMENDED = {
    "kube_pod_owner": "which controller owns each pod (kube-state-metrics); without it pods are guessed from names",
    "kube_replicaset_owner": "which Deployment owns each ReplicaSet (kube-state-metrics)",
    "kube_deployment_spec_replicas": "replica counts (kube-state-metrics)",
    "kube_pod_container_status_restarts_total": "restarts and OOM kills (kube-state-metrics)",
    "kube_node_info": "the node list, for the node bill (kube-state-metrics)",
    "kube_node_status_capacity": "node sizes, to price nodes the catalog doesn't name (kube-state-metrics)",
    "kube_node_labels": "node labels, to price nodes by instance type (kube-state-metrics)",
    "kube_persistentvolumeclaim_resource_requests_storage_bytes": "volume sizes, for storage cost (kube-state-metrics)",
}
KSM_ALLOWLIST = "--metric-labels-allowlist=pods=[team],namespaces=[team],nodes=[node.kubernetes.io/instance-type]"


@dataclass
class Check:
    group: str
    name: str
    status: str
    detail: str
    fix: str = ""


def _count(client: prom.PromClient, metric: str, *, at: float | None = None, where: str = "") -> int:
    rows = client.query(f"count(last_over_time({metric}{{{where}}}[1h]))", at=at)
    return int(float(rows[0]["value"][1])) if rows else 0


def check_config() -> list[Check]:
    out = []
    dirs = config.config_dirs()
    where = str(config.CONFIG_DIR) + ("" if len(dirs) == 1 else f" (catalogs fall back to {config.BUILTIN_CONFIG_DIR})")
    out.append(Check("config", "directory", OK if config.CONFIG_DIR.is_dir() else FAIL, where,
                     "" if config.CONFIG_DIR.is_dir() else "create it with `kubesage init`, or unset KUBESAGE_CONFIG_DIR"))
    loaders = (("models", lambda: config.load_models(), f"profile {config.models_profile() or 'default'}"),
               ("skus", lambda: config.load_skus(), f"profile {config.skus_profile() or 'default (demo)'}"))
    for name, load, label in loaders:
        try:
            loaded = load()
            extra = (f", {len(loaded.skus)} machine types, node label {loaded.node_label}" if name == "skus"
                     else f", {loaded.provider.base_url}")
            out.append(Check("config", name, OK, label + extra))
        except FileNotFoundError as exc:
            have = ", ".join(sorted(p or "default" for p in config.profile_files(name))) or "none"
            out.append(Check("config", name, FAIL, str(exc), f"profiles found: {have}"))
        except Exception as exc:  # a validation error names the bad field
            out.append(Check("config", name, FAIL, f"{label}: {exc}".splitlines()[0], "fix the file, then re-run"))
    for name, load in (("calendar", config.load_calendar), ("costs", config.load_costs)):
        path = config.site_path(f"{name}.yaml")
        try:
            loaded = load()
        except Exception as exc:
            out.append(Check("config", name, FAIL, f"{path}: {exc}".splitlines()[0], "fix the file, then re-run"))
            continue
        if not path.exists():
            out.append(Check("config", name, OK, f"{path.name} absent: nothing declared"))
        elif name == "calendar":
            out.append(Check("config", name, OK, f"{len(loaded.events)} event(s) in {path}"))
        else:
            out.append(Check("config", name, OK, f"team label {loaded.team_label!r}, {len(loaded.budgets)} budget(s) in {path}"))
    if config.skus_profile() == "" and config.CONFIG_DIR.resolve() == config.BUILTIN_CONFIG_DIR.resolve():
        out.append(Check("config", "prices", WARN, "the demo catalog (Azure names, kubesage.io/sku node label)",
                         "on a real cloud set KUBESAGE_SKUS=aws|gcp|azure, or run `kubesage init --cloud ...`"))
    return out


def check_timezone(tz: str) -> Check:
    try:
        ZoneInfo(tz)
        return Check("config", "timezone", OK, tz)
    except (ZoneInfoNotFoundError, ValueError):
        return Check("config", "timezone", FAIL, f"unknown timezone {tz!r}", "use an IANA name such as Europe/London (KUBESAGE_TZ)")


def check_models() -> Check:
    try:
        models = config.load_models()
    except Exception:
        return Check("models", "api key", SKIP, "the model profile did not load")
    env = models.provider.api_key_env
    if os.environ.get(env):
        return Check("models", "api key", OK, f"${env} is set: analyses call {models.provider.base_url}")
    return Check("models", "api key", WARN, f"${env} is not set: every model call runs in the labelled mock mode",
                 f"export {env}=... for live recommendations (see .env.example)")


def check_metrics(vm: str, namespace: str, days: int, client: prom.PromClient | None = None,
                  now: float | None = None) -> list[Check]:
    out = []
    try:
        settings = prom.describe()
    except prom.ConnectionSettingsError as exc:
        return [Check("metrics", "connection settings", FAIL, str(exc), "fix the KUBESAGE_PROM_* variable")]
    client = client or prom.PromClient(vm, timeout=20, journal=False)
    now = now or time.time()
    started = time.perf_counter()
    try:
        client.query("vector(1)", at=now)
    except prom.PromError as exc:
        hint = ("is the URL right (KUBESAGE_VM_URL / --vm)? For an authenticated endpoint set KUBESAGE_PROM_BEARER_TOKEN, "
                "KUBESAGE_PROM_BASIC_AUTH_USER or KUBESAGE_PROM_HEADERS; locally, `docker compose up -d` starts one")
        return [Check("metrics", "endpoint", FAIL, f"{vm}: {str(exc)[:200]}", hint)]
    ms = int((time.perf_counter() - started) * 1000)
    out.append(Check("metrics", "endpoint", OK, f"{vm} answered in {ms} ms" + (f" ({', '.join(settings)})" if settings else "")))

    for metric, why in REQUIRED.items():
        n = _count(client, metric, at=now)
        out.append(Check("metrics", metric, OK if n else FAIL, f"{n:,} series" if n else f"missing: {why}",
                         "" if n else "scrape the kubelets' cAdvisor endpoint and run kube-state-metrics "
                                      "(kube-prometheus-stack does both); locally, `kubesage simulate`"))
    for metric, why in RECOMMENDED.items():
        n = _count(client, metric, at=now)
        out.append(Check("metrics", metric, OK if n else WARN, f"{n:,} series" if n else f"missing: {why}",
                         "" if n else "run kube-state-metrics v2 and scrape it"))

    old = now - max(days - 1, 1) * 86400
    if _count(client, "container_memory_working_set_bytes", at=old):
        out.append(Check("metrics", "history", OK, f"data reaches back {days} days"))
    else:
        out.append(Check("metrics", "history", WARN, f"no data {days} days back",
                         f"recommendations rest on less history than --days {days}; keep more retention or pass a "
                         "smaller --days"))

    labels = client.query("count by (label_node_kubernetes_io_instance_type) (last_over_time(kube_node_labels[1h]))", at=now)
    if any(r["metric"].get("label_node_kubernetes_io_instance_type") for r in labels):
        out.append(Check("metrics", "instance types", OK, "node.kubernetes.io/instance-type is exported"))
    else:
        out.append(Check("metrics", "instance types", WARN, "kube_node_labels has no instance-type label: nodes are "
                         "priced from their size, or as the configured pool",
                         f"start kube-state-metrics with {KSM_ALLOWLIST}"))

    if namespace.strip() not in ("*", "all"):
        for ns in [n.strip() for n in namespace.split(",") if n.strip()]:
            n = _count(client, "container_memory_working_set_bytes", at=now, where=f'namespace="{ns}", container!=""')
            out.append(Check("metrics", f"namespace {ns}", OK if n else FAIL,
                             f"{n:,} container series" if n else "no running containers seen in the last hour",
                             "" if n else "check the name (--namespace / KUBESAGE_NAMESPACE), or use -A for all"))
    return out


def _run(cmd: list[str], timeout: float = 10) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None


def check_cluster() -> list[Check]:
    from kubesage.apply import kubectl_base

    kubectl = kubectl_base()
    if not (shutil.which(kubectl[0]) or os.path.exists(kubectl[0])):
        return [Check("cluster", "kubectl", WARN, "not found: costs and analyses work, apply and the live views don't",
                      "install kubectl, or `scripts/install-tools.sh` for the pinned one in .bin/")]
    out = []
    version = _run([*kubectl, "version", "--request-timeout=5s", "-o", "json"])
    if version is None or version.returncode != 0:
        detail = (version.stderr.strip().splitlines() or ["no answer"])[-1][:200] if version else "timed out"
        return [Check("cluster", "api server", WARN, f"unreachable: {detail}",
                      "set KUBECONFIG, or run in the cluster with the Helm chart")]
    out.append(Check("cluster", "api server", OK, "reachable"))
    crd = _run([*kubectl, "get", "crd", "scaledobjects.keda.sh", "--request-timeout=5s", "-o", "name"])
    if crd is not None and crd.returncode == 0:
        out.append(Check("cluster", "KEDA", OK, "ScaledObject CRD installed"))
    else:
        out.append(Check("cluster", "KEDA", WARN, "ScaledObject CRD not found: autoscaling recommendations won't apply",
                         "helm install keda kedacore/keda -n keda --create-namespace"))
    for controller, crd_name in (("Argo CD", "applications.argoproj.io"), ("Flux", "kustomizations.kustomize.toolkit.fluxcd.io")):
        found = _run([*kubectl, "get", "crd", crd_name, "--request-timeout=5s", "-o", "name"])
        if found is not None and found.returncode == 0:
            out.append(Check("cluster", controller, OK, f"installed: `kubesage bootstrap {controller.split()[0].lower()}` "
                                                         "wires the right-sizing overlays to it"))
    return out


def check_tools() -> list[Check]:
    out = []
    for tool, why in (("git", "`kubesage gitops` commits overlays"), ("gh", "`--open-pr` opens pull requests")):
        found = shutil.which(tool)
        out.append(Check("tools", tool, OK if found else WARN, found or f"not found: {why}",
                         "" if found else f"install {tool} if you need it"))
    if os.environ.get("KUBESAGE_API_TOKEN", "").strip():
        out.append(Check("tools", "api token", OK, "KUBESAGE_API_TOKEN is set for `kubesage serve`"))
    else:
        out.append(Check("tools", "api token", WARN, "KUBESAGE_API_TOKEN is not set: `kubesage serve` refuses to start",
                         "export KUBESAGE_API_TOKEN=$(openssl rand -hex 24)"))
    return out


def run(*, vm: str, namespace: str, days: int, tz: str, cluster: bool = True,
        client: prom.PromClient | None = None, now: float | None = None) -> list[Check]:
    checks = check_config() + [check_timezone(tz), check_models()]
    checks += check_metrics(vm, namespace, days, client=client, now=now)
    if cluster:
        checks += check_cluster()
    checks += check_tools()
    return checks


def as_json(checks: list[Check]) -> list[dict]:
    return [asdict(c) for c in checks]


def failed(checks: list[Check]) -> list[Check]:
    return [c for c in checks if c.status == FAIL]
