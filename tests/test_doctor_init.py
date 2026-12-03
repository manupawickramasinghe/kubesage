"""`kubesage doctor` and `kubesage init`: setup checks and a config directory of one's own."""
import json
import re

import pytest
import yaml

from kubesage import cli, config, doctor, scaffold
from kubesage.metrics.client import PromError

NOW = 1_790_000_000


class FakeProm:
    """Answers the doctor's count queries from a dict of metric -> series count."""

    def __init__(self, counts, *, down=False, history=True, instance_type=True, namespaces=("demo",)):
        self.counts, self.down, self.history = counts, down, history
        self.instance_type, self.namespaces = instance_type, set(namespaces)

    def query(self, q, at=None):
        if self.down:
            raise PromError("connection refused")
        if q == "vector(1)":
            return [{"metric": {}, "value": [at, "1"]}]
        if "label_node_kubernetes_io_instance_type" in q:
            return [{"metric": {"label_node_kubernetes_io_instance_type": "m6i.large" if self.instance_type else ""},
                     "value": [at, "3"]}]
        metric = re.search(r"last_over_time\((\w+)", q).group(1)
        if at is not None and at < NOW - 86400 and not self.history:
            return []
        if 'namespace="' in q:
            ns = re.search(r'namespace="([^"]+)"', q).group(1)
            return [{"metric": {}, "value": [at, "12"]}] if ns in self.namespaces else []
        n = self.counts.get(metric, 0)
        return [{"metric": {}, "value": [at, str(n)]}] if n else []


ALL = {m: 10 for m in [*doctor.REQUIRED, *doctor.RECOMMENDED]}


def by_name(checks):
    return {c.name: c for c in checks}


def test_a_complete_setup_passes(monkeypatch):
    monkeypatch.setenv("KUBESAGE_API_TOKEN", "t")
    checks = doctor.run(vm="http://prom", namespace="demo", days=30, tz="Europe/London", cluster=False,
                        client=FakeProm(ALL), now=NOW)
    assert not doctor.failed(checks)
    found = by_name(checks)
    assert found["endpoint"].status == "ok" and found["namespace demo"].detail == "12 container series"
    assert found["history"].status == "ok" and found["instance types"].status == "ok"


def test_missing_series_fail_or_warn_with_the_fix(monkeypatch):
    counts = {k: v for k, v in ALL.items() if k not in ("container_cpu_usage_seconds_total", "kube_node_labels")}
    checks = by_name(doctor.run(vm="http://prom", namespace="demo,ghost", days=30, tz="UTC", cluster=False,
                                client=FakeProm(counts, history=False, instance_type=False), now=NOW))
    assert checks["container_cpu_usage_seconds_total"].status == "fail"
    assert "kube-state-metrics" in checks["container_cpu_usage_seconds_total"].fix
    assert checks["kube_node_labels"].status == "warn"
    assert checks["history"].status == "warn"
    assert checks["instance types"].status == "warn" and doctor.KSM_ALLOWLIST in checks["instance types"].fix
    assert checks["namespace ghost"].status == "fail" and checks["namespace demo"].status == "ok"


def test_an_unreachable_endpoint_and_a_bad_timezone_fail():
    checks = by_name(doctor.run(vm="http://nowhere", namespace="*", days=30, tz="Mars/Olympus", cluster=False,
                                client=FakeProm({}, down=True), now=NOW))
    assert checks["endpoint"].status == "fail" and "KUBESAGE_PROM_BEARER_TOKEN" in checks["endpoint"].fix
    assert checks["timezone"].status == "fail"
    assert "container_cpu_usage_seconds_total" not in checks  # nothing more is asked of a dead endpoint


def test_broken_config_fails_and_the_demo_catalog_warns(tmp_path, monkeypatch):
    monkeypatch.delenv("KUBESAGE_SKUS", raising=False)
    checks = by_name(doctor.check_config())
    assert checks["prices"].status == "warn" and "KUBESAGE_SKUS" in checks["prices"].fix
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    (tmp_path / "skus.yaml").write_text("region: x\n")
    (tmp_path / "calendar.yaml").write_text("events: [{name: broken}]\n")
    checks = by_name(doctor.check_config())
    assert checks["skus"].status == "fail" and checks["calendar"].status == "fail"
    assert checks["models"].status == "ok" and checks["costs"].detail == "costs.yaml absent: nothing declared"
    monkeypatch.setenv("KUBESAGE_SKUS", "nope")
    assert "profiles found:" in by_name(doctor.check_config())["skus"].fix


def test_doctor_cli_exits_1_on_a_failure_and_prints_json(monkeypatch, capsys):
    monkeypatch.setattr(doctor.prom, "PromClient", lambda *a, **k: FakeProm({}, down=True))
    with pytest.raises(SystemExit, match="check\\(s\\) failed: endpoint"):
        cli.main(["doctor", "--no-cluster", "--json"])
    rows = json.loads(capsys.readouterr().out)
    assert {"group", "name", "status", "detail", "fix"} <= set(rows[0])
    monkeypatch.setattr(doctor.prom, "PromClient", lambda *a, **k: FakeProm(ALL))
    monkeypatch.setattr(doctor.time, "time", lambda: NOW)
    cli.main(["doctor", "--no-cluster", "--namespace", "demo"])
    assert "ready" in capsys.readouterr().out


@pytest.mark.parametrize("cloud", ["aws", "gcp", "azure", "demo"])
def test_init_writes_a_directory_every_loader_accepts(cloud, tmp_path, monkeypatch):
    target = tmp_path / "cfg"
    written = scaffold.init(target, cloud=cloud, tz="Europe/London", vm="http://localhost:8428",
                            namespaces="shop,api", helm=True)
    assert all(w.created for w in written)
    monkeypatch.setattr(config, "CONFIG_DIR", target)
    monkeypatch.delenv("KUBESAGE_SKUS", raising=False)
    skus = config.load_skus()
    assert skus.node_label == ("kubesage.io/sku" if cloud == "demo" else "node.kubernetes.io/instance-type")
    assert config.load_calendar().events == [] and config.load_costs().budgets == []
    assert "kube-system" in config.load_costs().shared_namespaces
    assert (target / "kubesage.env").stat().st_mode & 0o777 == 0o600
    env = dict(line.split("=", 1) for line in (target / "kubesage.env").read_text().splitlines() if "=" in line and not line.startswith("#"))
    assert env["KUBESAGE_CONFIG_DIR"] == str(target.resolve()) and len(env["KUBESAGE_API_TOKEN"]) == 48
    values = yaml.safe_load((target / "values.yaml").read_text())
    assert values["namespaces"] == ["shop", "api"] and "metrics" not in values  # localhost means nothing in-cluster
    assert values.get("skusProfile", "demo") == cloud and "skus.yaml" not in values["config"]["files"]
    assert set(values["config"]["files"]) == {"calendar.yaml", "costs.yaml"}


def test_init_keeps_existing_files_and_inlines_edited_prices(tmp_path):
    scaffold.init(tmp_path, cloud="aws", tz="UTC", vm="http://prom.monitoring:9090", namespaces="*")
    (tmp_path / "skus.yaml").write_text((tmp_path / "skus.yaml").read_text().replace("0.192", "0.15"))
    again = scaffold.init(tmp_path, cloud="aws", tz="UTC", vm="http://prom.monitoring:9090", namespaces="*", helm=True)
    assert [w.created for w in again] == [False, False, False, False, True]
    values = yaml.safe_load((tmp_path / "values.yaml").read_text())
    assert values["metrics"] == {"url": "http://prom.monitoring:9090"} and values["namespaces"] == []
    assert "0.15" in values["config"]["files"]["skus.yaml"]
    with pytest.raises(ValueError, match="unknown cloud"):
        scaffold.init(tmp_path, cloud="oracle", tz="UTC", vm="x", namespaces="*")
