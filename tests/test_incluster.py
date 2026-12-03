"""In-cluster deployment: image, read-only RBAC, CronJob+UI manifests, Argo CD and Flux examples."""
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
DEPLOY = ROOT / "deploy/k8s/kubesage"


def _docs(*names):
    out = []
    for name in names:
        out += [d for d in yaml.safe_load_all((DEPLOY / name).read_text()) if d]
    return out


def test_dockerfile_bakes_no_secret_and_installs_the_cli():
    dockerfile = (ROOT / "Dockerfile").read_text()
    assert "pip install" in dockerfile and "kubesage" in dockerfile
    code = "\n".join(l for l in dockerfile.splitlines() if not l.lstrip().startswith("#"))
    assert "MODEL_API_KEY=" not in code and "LLM|" not in code
    ignore = (ROOT / ".dockerignore").read_text()
    assert ".env" in ignore and ".venv" in ignore


def test_rbac_is_read_only():
    rbac = _docs("rbac.yaml")
    role = next(d for d in rbac if d["kind"] == "ClusterRole")
    verbs = {v for rule in role["rules"] for v in rule["verbs"]}
    assert verbs <= {"get", "list", "watch"}, f"write verbs leaked into ClusterRole: {verbs}"
    assert all(d["metadata"].get("namespace", "kubesage") == "kubesage" for d in rbac if d["kind"] != "ClusterRoleBinding" or True)


def test_kustomization_resources_exist_and_examples_are_excluded():
    kust = yaml.safe_load((DEPLOY / "kustomization.yaml").read_text())
    for name in kust["resources"]:
        assert (DEPLOY / name).exists(), name
    assert not any("example" in r for r in kust["resources"])


def test_ui_and_cronjob_share_image_env_and_pinned_requests():
    deployment, cronjob = _docs("deployment.yaml"), _docs("cronjob.yaml")
    dep = next(d for d in deployment if d["kind"] == "Deployment")
    job = next(d for d in cronjob if d["kind"] == "CronJob")
    pod = dep["spec"]["template"]["spec"]
    assert pod["serviceAccountName"] == "kubesage"
    container = pod["containers"][0]
    assert container["args"][:1] == ["serve"]
    assert container["resources"]["requests"] and container["resources"]["limits"]
    spec = job["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    analyze = spec["containers"][0]
    assert analyze["command"] == ["sh", "/app/scripts/in-cluster-analyze.sh"]
    assert (ROOT / "scripts/in-cluster-analyze.sh").exists()
    env = {e["name"] for e in analyze["env"]}
    assert {"MODEL_API_KEY", "KUBESAGE_VM_URL", "KUBESAGE_GITOPS_REPO_URL"} <= env
    assert job["spec"]["concurrencyPolicy"] == "Forbid"


def test_the_non_root_user_can_read_its_git_key_and_write_its_runs():
    dep = next(d for d in _docs("deployment.yaml") if d["kind"] == "Deployment")["spec"]["template"]["spec"]
    job = next(d for d in _docs("cronjob.yaml") if d["kind"] == "CronJob")["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    for pod in (dep, job):
        ctx = pod["securityContext"]
        assert ctx["runAsNonRoot"] and ctx["fsGroup"] == ctx["runAsUser"] == 10001
    key = next(v for v in job["volumes"] if v["name"] == "git-key")["secret"]
    # Root-owned and group-readable: the group is fsGroup. Owner-only (0400) is unreadable by uid 10001, and a
    # key the user owned itself would be refused by ssh for being group-readable.
    assert key["defaultMode"] == 0o440


def test_secrets_are_placeholders_and_gitops_examples_are_valid():
    text = (DEPLOY / "secret.example.yaml").read_text()
    assert "REPLACE-ME" in text
    body = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))
    assert "LLM|" not in body
    config = next(d for d in _docs("configmap.yaml") if d)
    assert config["metadata"]["name"] == "kubesage-config" and not config.get("data")
    for controller, groups in (("flux", ("source.toolkit", "kustomize.toolkit", "helm.toolkit")), ("argocd", ("argoproj.io",))):
        for name in ("kubesage.yaml", "rightsizing.yaml"):
            docs = [d for d in yaml.safe_load_all((ROOT / "deploy" / controller / name).read_text()) if d]
            assert docs and all(d["apiVersion"].startswith(groups) for d in docs), (controller, name)


def test_both_pods_read_the_operator_config_dir_and_keep_the_ring_off_dev_shm():
    dep = next(d for d in _docs("deployment.yaml") if d["kind"] == "Deployment")["spec"]["template"]["spec"]
    job = next(d for d in _docs("cronjob.yaml") if d["kind"] == "CronJob")["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    for pod in (dep, job):
        env = {e["name"]: e.get("value") for e in pod["containers"][0]["env"]}
        mounts = {m["name"]: m["mountPath"] for m in pod["containers"][0]["volumeMounts"]}
        assert env["KUBESAGE_CONFIG_DIR"] == mounts["config"] == "/etc/kubesage/config"
        assert env["KUBESAGE_RING"].startswith(mounts["tmp"])
        assert any(v.get("configMap", {}).get("name") == "kubesage-config" for v in pod["volumes"])


def test_no_kubesage_setting_collides_with_kubernetes_service_links():
    """A Service named kubesage makes Kubernetes inject KUBESAGE_PORT=tcp://..., KUBESAGE_SERVICE_HOST and
    KUBESAGE_PORT_8600_TCP* into pods that keep service links. A setting with one of those names would be
    overwritten, as KUBESAGE_PORT once was (the server exited: "is not a whole number")."""
    import re

    reserved = re.compile(r"^KUBESAGE_(PORT|SERVICE_HOST|SERVICE_PORT)(_|$)")
    names = set()
    for path in [*(ROOT / "kubesage").rglob("*.py"), ROOT / "scripts/in-cluster-analyze.sh"]:
        code = "\n".join(line.split("#", 1)[0] for line in path.read_text().splitlines())  # comments may name them
        names |= set(re.findall(r"\bKUBESAGE_[A-Z0-9_]+\b", code))
    assert not sorted(n for n in names if reserved.match(n))
    for name in ("deployment.yaml", "cronjob.yaml"):
        doc = next(d for d in _docs(name) if d["kind"] in ("Deployment", "CronJob"))
        spec = doc["spec"]["template"]["spec"] if doc["kind"] == "Deployment" else doc["spec"]["jobTemplate"]["spec"]["template"]["spec"]
        assert spec["enableServiceLinks"] is False


def test_kubectl_uses_the_pods_service_account_when_nothing_else_is_configured(tmp_path, monkeypatch):
    from kubesage import apply

    sa = tmp_path / "sa"
    sa.mkdir()
    (sa / "token").write_text("t0ken")
    (sa / "ca.crt").write_text("ca")
    (sa / "namespace").write_text("kubesage\n")
    monkeypatch.setattr(apply, "SERVICE_ACCOUNT", sa)
    monkeypatch.setattr(apply, "REPO_BIN", tmp_path / "no-bin")
    monkeypatch.setattr(apply.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("KUBECONFIG", raising=False)
    monkeypatch.delenv("KUBERNETES_SERVICE_HOST", raising=False)
    assert "--kubeconfig" not in apply.kubectl_base()  # not in a pod
    monkeypatch.setenv("KUBERNETES_SERVICE_HOST", "10.43.0.1")
    monkeypatch.setenv("KUBERNETES_SERVICE_PORT", "443")
    cmd = apply.kubectl_base()
    config = yaml.safe_load(Path(cmd[cmd.index("--kubeconfig") + 1]).read_text())
    assert config["clusters"][0]["cluster"] == {"server": "https://10.43.0.1:443", "certificate-authority": str(sa / "ca.crt")}
    assert config["users"][0]["user"] == {"tokenFile": str(sa / "token")}  # never the token itself
    assert config["contexts"][0]["context"]["namespace"] == "kubesage"
    monkeypatch.setenv("KUBECONFIG", "/somewhere/else")
    assert "--kubeconfig" not in apply.kubectl_base()  # an explicit config always wins
