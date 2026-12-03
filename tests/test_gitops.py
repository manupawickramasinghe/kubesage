"""GitOps export into a throwaway repo with a local bare remote; no network, no gh."""
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from kubesage import gitops, summary
from kubesage.pipeline import write_run

ROOT = Path(__file__).resolve().parent.parent
KUBECTL = ROOT / ".bin/kubectl"


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def gitops_repo(tmp_path):
    remote, repo = tmp_path / "remote.git", tmp_path / "gitops"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    git(repo, "config", "user.name", "Test")
    git(repo, "config", "user.email", "test@example.com")
    shutil.copytree(ROOT / "deploy/k8s/demo", repo / "base")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    git(repo, "remote", "add", "origin", str(remote))
    git(repo, "push", "-q", "-u", "origin", "main")
    return repo, remote


def test_export_commits_overlay_on_branch_and_pushes(result, tmp_path, gitops_repo):
    repo, remote = gitops_repo
    run = write_run(result, tmp_path / "runs/20260101-000000")
    out = gitops.export(run, repo, path="kubesage/demo", kustomize_base="../../base", push=True)

    assert out.branch == "kubesage/rightsize-20260101-000000"
    assert git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "main"  # left where it was
    assert git(remote, "rev-parse", out.branch) == out.commit
    assert git(repo, "log", "-1", "--format=%s", out.branch) == summary.title(result)
    files = git(repo, "ls-tree", "--name-only", out.branch, "kubesage/demo/").split("\n")
    assert "kubesage/demo/kustomization.yaml" in files and "kubesage/demo/REPORT.md" in files
    assert "kubesage/demo/checkout-web.keda.yaml" in files

    with pytest.raises(gitops.GitOpsError):  # same branch twice must not clobber anything
        gitops.export(run, repo, path="kubesage/demo", kustomize_base="../../base")


@pytest.mark.skipif(not KUBECTL.exists(), reason="needs .bin/kubectl (scripts/install-tools.sh)")
def test_overlay_builds_with_kustomize(result, tmp_path, gitops_repo):
    repo, _ = gitops_repo
    run = write_run(result, tmp_path / "runs/20260101-000000")
    out = gitops.export(run, repo, path="kubesage/demo", kustomize_base="../../base")
    git(repo, "switch", "-q", out.branch)
    built = subprocess.run([str(KUBECTL), "kustomize", str(repo / "kubesage/demo")], check=True,
                           capture_output=True, text=True).stdout
    docs = {(d["kind"], d["metadata"]["name"]): d for d in yaml.safe_load_all(built)}
    payment = docs[("Deployment", "payment-service")]["spec"]
    rec = next(w.recommendation for w in result.workloads if w.id == "demo/payment-service")
    assert payment["template"]["spec"]["containers"][0]["resources"]["requests"]["cpu"] == f"{rec.resources.cpu_request_m}m"
    assert payment["template"]["spec"]["nodeSelector"] == {"kubesage.io/sku": result.node_pool.choice.sku}
    assert "replicas" not in docs[("Deployment", "checkout-web")]["spec"]  # the ScaledObject owns it now
    assert docs[("Deployment", "catalog-api")]["spec"]["replicas"] == 2  # healthy and unscaled: untouched
    assert ("ScaledObject", "report-worker") in docs


def test_report_keeps_the_node_pool_notes_and_burst_warning(result):
    # Review F17: REPORT.md (the GitOps PR body) dropped the pool notes, including the burst-capacity warning.
    assert result.node_pool and result.node_pool.notes
    md = summary.markdown(result)
    for note in result.node_pool.notes:
        assert f"- note: {note}" in md


# ── several namespaces, Argo CD waves, the replica hand-over, pull requests without gh ─────────────────────

@pytest.fixture(scope="module")
def two_namespaces(stats):
    from kubesage.config import load_models, load_skus
    from kubesage.llm.client import LLMClient
    from kubesage.pipeline import analyze

    both = [s for s in stats.values()] + [s.model_copy(update={"namespace": "staging"}) for s in stats.values()]
    return analyze(both, llm=LLMClient(load_models(), "mock"), catalog=load_skus(), namespace="demo,staging",
                   days=30, tz="Asia/Colombo", raw_points=10_000)


@pytest.fixture
def two_bases(gitops_repo):
    repo, remote = gitops_repo
    for ns in ("demo", "staging"):
        (repo / "apps" / ns).mkdir(parents=True)
        (repo / "apps" / ns / "kustomization.yaml").write_text(
            f"apiVersion: kustomize.config.k8s.io/v1beta1\nkind: Kustomization\nnamespace: {ns}\nresources: [../../base]\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "apps")
    return repo, remote


def test_a_run_over_several_namespaces_exports_one_overlay_each(two_namespaces, tmp_path, two_bases):
    repo, remote = two_bases
    run = write_run(two_namespaces, tmp_path / "runs/20260101-000000")
    with pytest.raises(gitops.GitOpsError, match="must contain {namespace}"):
        gitops.export(run, repo, path="kubesage/demo", kustomize_base="../../apps/demo")
    out = gitops.export(run, repo, path="kubesage/{namespace}", kustomize_base="../../apps/{namespace}", push=True)
    assert git(remote, "rev-parse", out.branch) == out.commit
    tree = git(repo, "ls-tree", "-r", "--name-only", out.branch, "kubesage/").split("\n")
    for ns in ("demo", "staging"):
        assert f"kubesage/{ns}/kustomization.yaml" in tree and f"kubesage/{ns}/REPORT.md" in tree
        assert f"kubesage/{ns}/checkout-web.keda.yaml" in tree  # the <namespace>. prefix is gone
    kust = yaml.safe_load(git(repo, "show", f"{out.branch}:kubesage/staging/kustomization.yaml"))
    assert kust["resources"][0] == "../../apps/staging"
    so = yaml.safe_load(git(repo, "show", f"{out.branch}:kubesage/staging/checkout-web.keda.yaml"))
    assert so["metadata"]["namespace"] == "staging"
    assert so["metadata"]["annotations"][gitops.SYNC_WAVE] == "1"  # after the workloads, under Argo CD
    if KUBECTL.exists():
        git(repo, "switch", "-q", out.branch)
        built = subprocess.run([str(KUBECTL), "kustomize", str(repo / "kubesage/staging")], check=True,
                               capture_output=True, text=True).stdout
        docs = list(yaml.safe_load_all(built))
        assert {d["metadata"].get("namespace") for d in docs if d["kind"] != "Namespace"} == {"staging"}
        assert "replicas" not in next(d for d in docs if d["kind"] == "Deployment" and d["metadata"]["name"] == "checkout-web")["spec"]


def test_report_tells_how_to_hand_replicas_to_keda(result, tmp_path, gitops_repo):
    repo, _ = gitops_repo
    run = write_run(result, tmp_path / "runs/20260101-000000")
    out = gitops.export(run, repo, path="kubesage/{namespace}", kustomize_base="../../base")
    report = git(repo, "show", f"{out.branch}:kubesage/demo/REPORT.md")
    assert "## Before merging: hand spec.replicas to KEDA" in report
    replicas = {s.name: s.replicas for s in result.stats}
    keda = [n.removesuffix(".keda.yaml") for n in out.files if n.endswith(".keda.yaml")]
    for name in keda:
        line = f"metadata: {{name: {name}, namespace: demo}}, spec: {{replicas: {replicas[name]}}}"
        assert (line in report) == (replicas[name] > 1), name
    commands = [l for l in report.splitlines() if l.startswith("{apiVersion")]
    assert all(yaml.safe_load(c)["kind"] == "Deployment" for c in commands)


def test_open_pr_goes_through_the_forge_api_when_a_token_is_set(result, tmp_path, gitops_repo, monkeypatch):
    repo, _ = gitops_repo
    calls = []
    monkeypatch.setenv("KUBESAGE_GIT_TOKEN", "tok")
    monkeypatch.setattr(gitops.forge, "from_env", lambda url, **kw: calls.append((url, kw)) or "https://forge/pr/7")
    run = write_run(result, tmp_path / "runs/20260101-000000")
    out = gitops.export(run, repo, kustomize_base="../../base", open_pr=True)
    assert out.pr_url == "https://forge/pr/7" and out.pushed
    url, kw = calls[0]
    assert url.endswith("remote.git") and kw["head"] == out.branch and kw["base"] == "main"
    assert kw["title"] == summary.title(result) and "hand spec.replicas" in kw["body"]
