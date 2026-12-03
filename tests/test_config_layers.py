"""Config directories that hold only what the operator changed, and the real-cloud price catalogs."""
import pytest
import yaml

from kubesage import cli, config

CLOUDS = ("aws", "gcp", "azure")


@pytest.fixture
def user_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.delenv("KUBESAGE_SKUS", raising=False)
    monkeypatch.delenv("KUBESAGE_MODELS", raising=False)
    return tmp_path


def test_catalogs_fall_back_to_the_built_in_ones_and_site_files_never_do(user_dir):
    assert config.config_dirs() == [user_dir, config.BUILTIN_CONFIG_DIR]
    assert config.load_models().tiers  # models.yaml from the image
    assert config.load_skus().pricing_reference == "D4s_v5"
    # The demo shop's calendar and budgets must not reach a real cluster through the fallback.
    assert config.load_calendar().events == [] and config.load_costs().budgets == []
    (user_dir / "skus.yaml").write_text((config.BUILTIN_CONFIG_DIR / "skus.gcp.yaml").read_text())
    assert config.load_skus().region == "gcp-us-central1"  # the operator's copy wins


def test_a_missing_profile_names_every_place_it_looked(user_dir):
    with pytest.raises(FileNotFoundError, match="skus.nope.yaml not found in"):
        config.load_skus("nope")


def test_profile_files_lists_both_directories_and_the_operator_wins(user_dir):
    (user_dir / "models.mine.yaml").write_text("provider: {base_url: http://x}\ntiers: {}\n")
    (user_dir / "models.cerebras.yaml").write_text("provider: {base_url: http://y}\ntiers: {}\n")
    found = config.profile_files("models")
    assert {"", "cerebras", "mine"} <= set(found)
    assert found["cerebras"].parent == user_dir and found[""].parent == config.BUILTIN_CONFIG_DIR
    assert set(config.profile_files("skus")) >= {"", *CLOUDS}


@pytest.mark.parametrize("cloud", CLOUDS)
def test_cloud_catalogs_are_complete_and_keyed_by_the_well_known_label(cloud, monkeypatch):
    monkeypatch.setenv("KUBESAGE_SKUS", cloud)
    catalog = config.load_skus()
    names = [s.name for s in catalog.skus]
    assert len(names) == len(set(names))
    assert catalog.node_label == "node.kubernetes.io/instance-type"
    catalog.get(catalog.pricing_reference), catalog.get(catalog.current_pool.sku)
    assert all(s.hourly_usd > 0 and s.vcpu > 0 and s.memory_gib > 0 for s in catalog.skus)
    assert sum(s.planner for s in catalog.skus) >= 6  # enough choice for the node-pool planner
    core, gib = catalog.unit_prices()
    assert 0.005 < core < 0.1 and gib == pytest.approx(core / catalog.cpu_to_gib_cost_ratio)


def test_azure_names_match_what_aks_labels_its_nodes():
    catalog = config.load_skus("azure")
    assert all(s.name.startswith("Standard_") for s in catalog.skus)
    demo = config.load_skus("")
    # Either spelling on either side finds the same machine.
    assert catalog.find("Standard_D4s_v5").name == catalog.find("d4s_v5").name == "Standard_D4s_v5"
    assert demo.find("Standard_D4s_v5").name == "D4s_v5"
    assert demo.find("m6i.large") is None and demo.find(None) is None and demo.find("") is None


def test_calendar_approve_writes_into_the_operator_directory(user_dir, monkeypatch, tmp_path):
    from kubesage.calendar_suggest import append_event
    from kubesage.config import CalendarEvent

    event = CalendarEvent(name="Sale", kind="sale", date="2026-12-01", traffic_multiplier=2)
    append_event(config.site_path("calendar.yaml"), event, approved=True)
    assert yaml.safe_load((user_dir / "calendar.yaml").read_text())["events"][0]["name"] == "Sale"
    assert "Sale" not in (config.BUILTIN_CONFIG_DIR / "calendar.yaml").read_text()


def test_cli_flags_default_from_the_environment(monkeypatch):
    seen = []
    monkeypatch.setattr(cli, "cmd_stats", seen.append)
    monkeypatch.setattr(cli, "cmd_analyze", seen.append)
    monkeypatch.setenv("KUBESAGE_NAMESPACE", "shop,api")
    monkeypatch.setenv("KUBESAGE_DAYS", "14")
    monkeypatch.setenv("KUBESAGE_VM_URL", "http://prom:9090")
    monkeypatch.setenv("KUBESAGE_OUT_DIR", "/tmp/runs")
    monkeypatch.setenv("KUBESAGE_MODE", "mock")
    cli.main(["stats"])
    cli.main(["analyze", "--days", "7"])
    assert (seen[0].namespace, seen[0].days, seen[0].vm) == ("shop,api", 14, "http://prom:9090")
    assert (seen[1].days, seen[1].out_dir, seen[1].mode) == (7, "/tmp/runs", "mock")  # a flag still wins
    monkeypatch.setenv("KUBESAGE_DAYS", "many")
    with pytest.raises(SystemExit, match="KUBESAGE_DAYS='many' is not a whole number"):
        cli.main(["stats"])
