"""charts/kubesage: rendered with helm when it is installed (the CI manifests job installs it), plus checks
that need no helm at all."""
import json
import os
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
CHART = ROOT / "charts/kubesage"
HELM = os.environ.get("HELM") or shutil.which("helm")
needs_helm = pytest.mark.skipif(not HELM, reason="needs helm (set HELM=/path/to/helm)")


def render(*args: str) -> list[dict]:
    out = subprocess.run([HELM, "template", "ks", str(CHART), "-n", "kubesage", *args], check=True,
                         capture_output=True, text=True).stdout
    return [d for d in yaml.safe_load_all(out) if d]


def kinds(docs):
    return {(d["kind"], d["metadata"]["name"]): d for d in docs}


def pod(doc):
    spec = doc["spec"]
    return (spec["jobTemplate"]["spec"]["template"]["spec"] if doc["kind"] == "CronJob" else spec["template"]["spec"])


def env(container):
    return {e["name"]: e.get("value", e.get("valueFrom")) for e in container["env"]}


def test_chart_versions_follow_the_package_and_the_schema_is_valid_json():
    chart = yaml.safe_load((CHART / "Chart.yaml").read_text())
    package = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    from kubesage import __version__

    assert chart["appVersion"] == package == chart["version"] == __version__
    schema = json.loads((CHART / "values.schema.json").read_text())
    values = yaml.safe_load((CHART / "values.yaml").read_text())
    assert set(values) <= set(schema["properties"]), "every top-level value needs a schema entry"


@needs_helm
def test_defaults_install_a_read_only_ui_and_weekly_job():
    docs = kinds(render())
    role = docs[("ClusterRole", "ks-kubesage-readonly")]
    assert {v for rule in role["rules"] for v in rule["verbs"]} <= {"get", "list", "watch"}
    ui = pod(docs[("Deployment", "ks-kubesage")])
    job = pod(docs[("CronJob", "ks-kubesage-analyze")])
    for spec in (ui, job):
        c = spec["containers"][0]
        e = env(c)
        assert e["KUBESAGE_CONFIG_DIR"] == "/etc/kubesage/config" and e["KUBESAGE_NAMESPACE"] == "*"
        assert e["KUBESAGE_KUBESTATS"] == "off" and e["KUBESAGE_RING"].startswith("/tmp/")
        assert c["securityContext"]["readOnlyRootFilesystem"] and spec["securityContext"]["runAsNonRoot"]
        assert c["image"] == "ghcr.io/manupawickramasinghe/kubesage:0.2.0"
    assert "KUBESAGE_GITOPS_REPO_URL" not in env(job["containers"][0])  # analyze-only until gitops is on
    assert docs[("ConfigMap", "ks-kubesage-config")]["data"] == {}
    secret = docs[("Secret", "ks-kubesage")]["stringData"]
    assert len(secret["API_TOKEN"]) == 40 and set(secret) == {"API_TOKEN"}
    assert docs[("Deployment", "ks-kubesage")]["spec"]["strategy"] == {"type": "Recreate"}


@needs_helm
def test_every_option_renders_where_it_belongs():
    docs = kinds(render("-f", str(CHART / "ci/full-values.yaml")))
    job = pod(docs[("CronJob", "ks-kubesage-analyze")])
    e = env(job["containers"][0])
    assert e["KUBESAGE_GITOPS_REPO_URL"] == "git@github.com:example/gitops.git" and e["KUBESAGE_GITOPS_OPEN_PR"] == "true"
    assert e["KUBESAGE_NAMESPACE"] == "shop,api" and e["KUBESAGE_SKUS"] == "aws" and e["KUBESAGE_MODELS"] == "cerebras"
    assert e["KUBESAGE_PROM_HEADERS"] == "X-Extra=1,X-Scope-OrgID=team-a"
    assert e["KUBESAGE_PROM_CA_FILE"] == "/etc/kubesage/prom-tls/ca.crt" and "KUBESAGE_PROM_KEY_FILE" in e
    assert e["CEREBRAS_API_KEY"]["secretKeyRef"]["key"] == "MODEL_API_KEY"
    assert e["KUBESAGE_GIT_TOKEN"]["secretKeyRef"] == {"name": "kubesage-git-token", "key": "token"}
    key = next(v for v in job["volumes"] if v["name"] == "git-key")["secret"]
    assert key["defaultMode"] == 0o440  # readable by uid 10001 through fsGroup
    assert docs[("CronJob", "ks-kubesage-analyze")]["spec"]["timeZone"] == "Europe/London"
    files = docs[("ConfigMap", "ks-kubesage-config")]["data"]
    assert set(files) == {"calendar.yaml", "costs.yaml"} and "Black Friday" in files["calendar.yaml"]
    assert ("CronJob", "ks-kubesage-budgets") in docs and ("ServiceMonitor", "ks-kubesage") in docs
    assert ("Ingress", "ks-kubesage") in docs and ("NetworkPolicy", "ks-kubesage") in docs
    sm = docs[("ServiceMonitor", "ks-kubesage")]["spec"]["endpoints"][0]
    assert sm["authorization"]["credentials"] == {"name": "ks-kubesage", "key": "API_TOKEN"}
    assert docs[("Secret", "ks-kubesage")]["stringData"]["PROM_BASIC_AUTH_PASSWORD"] == "s3cret"


@needs_helm
def test_argocd_shape_generates_nothing_and_uses_the_existing_secret():
    docs = kinds(render("-f", str(CHART / "ci/argocd-values.yaml")))
    assert not any(kind == "Secret" for kind, _ in docs)
    assert not any(kind == "PersistentVolumeClaim" for kind, _ in docs)
    ui = env(pod(docs[("Deployment", "ks-kubesage")])["containers"][0])
    assert ui["KUBESAGE_API_TOKEN"]["secretKeyRef"]["name"] == "kubesage-secrets"
    assert ui["KUBESAGE_PROM_BEARER_TOKEN_FILE"] == "/var/run/secrets/kubernetes.io/serviceaccount/token"
    # Rendering twice gives the same objects: Argo CD would otherwise show the app out of sync forever.
    assert render("-f", str(CHART / "ci/argocd-values.yaml")) == list(docs.values())


@needs_helm
@pytest.mark.parametrize("args, message", [
    (["--set", "analysis.gitops.enabled=true"], "needs analysis.gitops.repoUrl"),
    (["--set", "analysis.gitops.enabled=true", "--set", "analysis.gitops.repoUrl=x", "--set", "analysis.gitops.openPr=true"],
     "needs analysis.gitops.auth.tokenSecret"),
    (["--set", "secrets.create=false"], "set secrets.existingSecret"),
    (["--set", "namespace=shop"], "additional properties 'namespace' not allowed"),
    (["--set-string", "config.files.calendar\\.txt=x"], "is not a config file name"),
])
def test_mistakes_fail_at_render_time_with_the_fix(args, message):
    proc = subprocess.run([HELM, "template", "ks", str(CHART), *args], capture_output=True, text=True)
    assert proc.returncode != 0 and message in proc.stderr, proc.stderr


@needs_helm
def test_init_helm_values_render(tmp_path):
    from kubesage import scaffold

    scaffold.init(tmp_path, cloud="gcp", tz="Europe/London", vm="http://prometheus.monitoring:9090",
                  namespaces="shop", helm=True)
    docs = kinds(render("-f", str(tmp_path / "values.yaml")))
    e = env(pod(docs[("Deployment", "ks-kubesage")])["containers"][0])
    assert (e["KUBESAGE_SKUS"], e["KUBESAGE_TZ"], e["KUBESAGE_NAMESPACE"]) == ("gcp", "Europe/London", "shop")
    assert set(docs[("ConfigMap", "ks-kubesage-config")]["data"]) == {"calendar.yaml", "costs.yaml"}
