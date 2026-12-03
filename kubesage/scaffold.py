"""`kubesage init`: a config directory of your own, ready for `kubesage doctor`, the CLI, Docker or the chart.

It writes what is yours to decide (prices for your cloud, your calendar, your teams and budgets) and nothing that
the built-in catalogs already cover: models come from the image unless you add a models.yaml. Existing files are
kept unless --force.
"""
from __future__ import annotations

import secrets
from dataclasses import dataclass
from pathlib import Path

import yaml

from kubesage import config, yamlutil

CLOUDS = ("aws", "gcp", "azure", "demo")
STORAGE_USD = {"aws": 0.08, "gcp": 0.10, "azure": 0.12, "demo": 0.08}  # gp3, pd-balanced, Premium SSD v2-ish
STORAGE_NOTE = {"aws": "EBS gp3", "gcp": "pd-balanced", "azure": "Premium SSD", "demo": "the demo's disks"}

CALENDAR = """# Your business calendar: what traffic to expect, and when. KubeSage pre-warms these windows with KEDA cron
# triggers; it never invents an event. See docs/calendar.md. Drafts from your own metrics or an .ics export:
#   kubesage calendar suggest          kubesage calendar import holidays.ics
prewarm_minutes: 15
events: []
# Examples (workloads are "namespace/name", a bare "name" in any namespace, or "*" for all):
#  - {name: Working hours, kind: working-hours, days: "1-5", start_time: "08:00", end_time: "18:00",
#     traffic_multiplier: 1.5, workloads: [shop/checkout, shop/catalog]}
#  - {name: Black Friday, kind: sale, date: "2026-11-27", start_time: "00:00", end_time: "23:59",
#     traffic_multiplier: 3, prewarm_minutes: 60, workloads: [shop/checkout]}
"""

COSTS = """# Cost allocation: who owns what, which costs everyone shares, and what each may spend. See docs/costs.md.
# The pod (or namespace) label that names the owning team. kube-state-metrics exports labels only when told:
#   --metric-labels-allowlist=pods=[team],namespaces=[team],nodes=[node.kubernetes.io/instance-type]
team_label: team
namespace_teams: {}
#  shop: storefront
#  payments: payments
# Namespaces every team depends on: their cost and idle capacity are spread over the rest.
shared_namespaces: [kube-system, monitoring, ingress-nginx, cert-manager, keda, argocd, flux-system, kubesage]
storage_usd_per_gib_month: %(storage)s  # %(storage_note)s list price; edit to your contract
# `kubesage budgets` (and the chart's budgets CronJob) fails when one is over.
budgets: []
#  - {scope: cluster, monthly_usd: 5000}
#  - {scope: team, name: storefront, monthly_usd: 1500}
#  - {scope: namespace, name: staging, monthly_usd: 200}
"""


@dataclass
class Written:
    path: Path
    created: bool  # False: it existed and was kept


def _write(path: Path, text: str, force: bool) -> Written:
    if path.exists() and not force:
        return Written(path, False)
    path.write_text(text)
    return Written(path, True)


def env_file(directory: Path, *, cloud: str, tz: str, vm: str, namespaces: str) -> str:
    env = directory / "kubesage.env"
    lines = [f"# Load with:  set -a; . {env if env.is_absolute() else './' + env.as_posix()}; set +a",
             f"KUBESAGE_CONFIG_DIR={directory.resolve()}",
             f"KUBESAGE_TZ={tz}", f"KUBESAGE_VM_URL={vm}", f"KUBESAGE_NAMESPACE={namespaces}",
             "# Gates `kubesage serve`'s API. Keep this file private (it is created mode 600).",
             f"KUBESAGE_API_TOKEN={secrets.token_hex(24)}",
             "# An LLM key for live recommendations; without it everything runs in the labelled mock mode.",
             "MODEL_API_KEY="]
    if cloud == "demo":
        lines.insert(2, "# The demo catalog: config/skus.yaml in the image")
    return "\n".join(lines) + "\n"


LOCAL = ("://localhost", "://127.0.0.1", "://[::1]")


def helm_values(directory: Path, *, cloud: str, tz: str, vm: str, namespaces: str) -> dict:
    """Values for charts/kubesage with this directory's files inlined, so the chart carries your config. A price
    list still equal to the shipped one is named by profile instead of copied; a localhost metrics URL means
    nothing inside the cluster, so the chart's default (the Prometheus Operator's service) stays."""
    values: dict = {}
    if not any(local in vm for local in LOCAL):
        values["metrics"] = {"url": vm}
    values["timezone"] = tz
    values["namespaces"] = [n for n in (s.strip() for s in namespaces.split(",")) if n and n not in ("*", "all")]
    files = {}
    if cloud != "demo":
        values["skusProfile"] = cloud
        mine = directory / "skus.yaml"
        if mine.exists() and mine.read_text() != (config.BUILTIN_CONFIG_DIR / f"skus.{cloud}.yaml").read_text():
            files["skus.yaml"] = mine.read_text()
    for name in ("calendar.yaml", "costs.yaml", "models.yaml"):
        path = directory / name
        if path.exists():
            files[name] = path.read_text()
    values["config"] = {"files": files}
    return values


def init(directory: Path, *, cloud: str, tz: str, vm: str, namespaces: str, force: bool = False,
         helm: bool = False) -> list[Written]:
    if cloud not in CLOUDS:
        raise ValueError(f"unknown cloud {cloud!r}; one of {', '.join(CLOUDS)}")
    directory.mkdir(parents=True, exist_ok=True)
    out = []
    if cloud != "demo":
        source = config.BUILTIN_CONFIG_DIR / f"skus.{cloud}.yaml"
        out.append(_write(directory / "skus.yaml", source.read_text(), force))
    out.append(_write(directory / "calendar.yaml", CALENDAR, force))
    out.append(_write(directory / "costs.yaml", COSTS % {"storage": STORAGE_USD[cloud], "storage_note": STORAGE_NOTE[cloud]},
                      force))
    env = _write(directory / "kubesage.env", env_file(directory, cloud=cloud, tz=tz, vm=vm, namespaces=namespaces), force)
    if env.created:
        env.path.chmod(0o600)
    out.append(env)
    if helm:
        values = helm_values(directory, cloud=cloud, tz=tz, vm=vm, namespaces=namespaces)
        text = ("# Generated by `kubesage init --helm-values`.\n"
                "#   helm install kubesage charts/kubesage -n kubesage --create-namespace -f " +
                str(directory / "values.yaml") + "\n" + yamlutil.dump(values))
        out.append(_write(directory / "values.yaml", text, force))
    # Everything written must load: a typo in a template here would only surface in the user's first analysis.
    for w in out:
        if w.path.suffix == ".yaml" and w.path.name != "values.yaml":
            yaml.safe_load(w.path.read_text())
    return out
