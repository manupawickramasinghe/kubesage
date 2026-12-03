"""Typed loaders for config/models.yaml, config/skus.yaml, config/calendar.yaml and config/costs.yaml.

Where the files come from:
- KUBESAGE_CONFIG_DIR (default: the repo's config/) is the operator's directory.
- Catalogs (models*.yaml, skus*.yaml) fall back to the built-in copies when that directory lacks them, so a
  ConfigMap or a `kubesage init` directory only needs the files it changes.
- The site files (calendar.yaml, costs.yaml) never fall back: the built-in ones describe the demo shop, and
  its sales and budgets must not leak into a real cluster. Absent means "nothing declared".
- KUBESAGE_MODELS=<name> picks models.<name>.yaml, KUBESAGE_SKUS=<name> picks skus.<name>.yaml (aws, gcp,
  azure ship), in either directory.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field

BUILTIN_CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"
CONFIG_DIR = Path(os.environ.get("KUBESAGE_CONFIG_DIR") or BUILTIN_CONFIG_DIR)
CLOUD_PROFILES = ("azure", "aws", "gcp")  # shipped as config/skus.<name>.yaml


class TierConfig(BaseModel):
    model: str
    label: str = ""  # short display name for the tier, e.g. "Spark"; defaults to the tier key
    input_per_mtok: float = Field(ge=0)
    output_per_mtok: float = Field(ge=0)
    cached_input_per_mtok: float | None = Field(default=None, ge=0)
    max_output_tokens: int = Field(default=2000, ge=1)
    temperature: float = 0.1
    extra_body: dict = Field(default_factory=dict)

    def cost(self, input_tokens: int, cached_tokens: int, output_tokens: int) -> float:
        cached_rate = self.input_per_mtok if self.cached_input_per_mtok is None else self.cached_input_per_mtok
        fresh = max(input_tokens - cached_tokens, 0)
        return (fresh * self.input_per_mtok + cached_tokens * cached_rate + output_tokens * self.output_per_mtok) / 1e6


class ProviderConfig(BaseModel):
    base_url: str
    api_key_env: str = "MODEL_API_KEY"
    timeout_s: float = 120


class ModelsConfig(BaseModel):
    provider: ProviderConfig
    tiers: dict[str, TierConfig]


class Sku(BaseModel):
    name: str
    family: str
    vcpu: int
    memory_gib: float
    hourly_usd: float = Field(ge=0)
    local_nvme_gib: float | None = None
    planner: bool = True  # False: offered to the agent team, but not to the right-sizing node-pool planner

    @property
    def burstable(self) -> bool:
        return self.family == "burstable"


class NodePool(BaseModel):
    sku: str
    nodes: int


class SkuCatalog(BaseModel):
    region: str
    hours_per_month: float = 730
    pricing_reference: str
    cpu_to_gib_cost_ratio: float = 7.5
    allocatable_cpu: float = 0.9
    allocatable_mem: float = 0.8
    min_nodes: int = 2
    current_pool: NodePool
    node_label: str = "kubesage.io/sku"
    skus: list[Sku]

    def get(self, name: str) -> Sku:
        for sku in self.skus:
            if sku.name == name:
                return sku
        raise KeyError(f"unknown SKU {name!r}")

    def find(self, label_value: str | None) -> Sku | None:
        """The catalog entry a node's instance-type label names, forgiving case and Azure's `Standard_` prefix
        on either side: AKS labels nodes `Standard_D4s_v5`, and catalogs may spell it either way."""
        key = _sku_key(label_value or "")
        return next((s for s in self.skus if _sku_key(s.name) == key), None) if key else None

    def unit_prices(self) -> tuple[float, float]:
        """(USD per core-hour, USD per GiB-hour) derived from the reference SKU."""
        ref = self.get(self.pricing_reference)
        core = ref.hourly_usd / (ref.vcpu + ref.memory_gib / self.cpu_to_gib_cost_ratio)
        return core, core / self.cpu_to_gib_cost_ratio


class CalendarEvent(BaseModel):
    """One operator-declared business event: a sale, holiday rush or working-hours window.

    This is the only source of future dates and traffic expectations. The LLM may reason about these
    events and the peaks found in metrics; it must never invent an event that is not declared here.
    """

    name: str
    kind: str = "other"  # working-hours | sale | holiday | promotion | other
    days: str | None = None  # weekly: cron day-of-week, Sunday=0 ("1-5", "0,6", "*")
    date: str | None = None  # one-off / yearly: "2026-11-27"
    repeat_yearly: bool = False
    start_date: str | None = None  # yearly range start, "MM-DD"
    end_date: str | None = None  # yearly range end, "MM-DD"
    start_time: str = "09:00"  # local "HH:MM"
    end_time: str = "17:00"
    traffic_multiplier: float = Field(default=1.0, gt=0)
    prewarm_minutes: int | None = Field(default=None, ge=0, le=240)
    cooldown_minutes: int = Field(default=0, ge=0, le=240)
    workloads: list[str] = Field(default_factory=lambda: ["*"])
    note: str = ""

    def model_post_init(self, __context) -> None:
        schedules = [self.days is not None, self.date is not None, self.start_date is not None]
        if sum(schedules) != 1:
            raise ValueError(f"calendar event {self.name!r} needs exactly one of days, date or start_date/end_date")
        if self.start_date is not None and self.end_date is None:
            raise ValueError(f"calendar event {self.name!r} needs end_date with start_date")
        if self.days is not None and not _valid_days(self.days):
            raise ValueError(f"calendar event {self.name!r} has bad days {self.days!r} "
                             "(cron day-of-week: '*', a day 0-6, a range like 1-5, or a list like 0,6)")
        for label, value in (("start_time", self.start_time), ("end_time", self.end_time)):
            hour, _, minute = value.partition(":")
            if not (hour.isdigit() and minute.isdigit() and 0 <= int(hour) < 24 and 0 <= int(minute) < 60):
                raise ValueError(f"calendar event {self.name!r} has bad {label} {value!r}")

    @property
    def weekly(self) -> bool:
        """Weekly events fit the KEDA cron subset; dated events are forecast-only (see forecast.py)."""
        return self.days is not None


def _sku_key(name: str) -> str:
    return name.strip().lower().removeprefix("standard_")


def _valid_days(field: str) -> bool:
    """The KEDA cron day-of-week subset: '*', single days, ranges and lists, Sunday=0..Saturday=6."""
    if field == "*":
        return True
    for part in field.split(","):
        lo, dash, hi = part.partition("-")
        if not lo.isdigit() or (dash and not hi.isdigit()):
            return False
        if not (0 <= int(lo) <= (int(hi) if dash else int(lo)) <= 6):
            return False
    return True


class BusinessCalendar(BaseModel):
    prewarm_minutes: int = Field(default=15, ge=0, le=240)
    events: list[CalendarEvent] = Field(default_factory=list)

    def for_workload(self, name: str, namespace: str | None = None) -> list[CalendarEvent]:
        """Events that name this workload. An entry `namespace/name` means that one workload; a bare `name` means
        the workload of that name in any namespace, which is right for one namespace and too wide for a cluster
        whose staging copy shares its names with production."""
        wanted = {"*", name} | ({f"{namespace}/{name}"} if namespace else set())
        return [e for e in self.events if wanted & set(e.workloads)]


def config_dirs() -> list[Path]:
    """Catalog lookup order: the operator's directory, then the built-in defaults."""
    dirs = [CONFIG_DIR]
    if CONFIG_DIR.resolve() != BUILTIN_CONFIG_DIR.resolve():
        dirs.append(BUILTIN_CONFIG_DIR)
    return dirs


def catalog_path(name: str) -> Path:
    """The first `name` found in config_dirs(). Raises FileNotFoundError naming every place it looked."""
    for d in config_dirs():
        if (d / name).is_file():
            return d / name
    raise FileNotFoundError(f"{name} not found in {' or '.join(str(d) for d in config_dirs())}")


def site_path(name: str) -> Path:
    """calendar.yaml / costs.yaml: only ever the operator's directory (see the module docstring)."""
    return CONFIG_DIR / name


def profile_files(kind: str) -> dict[str, Path]:
    """Every profile of a catalog kind ("models" or "skus") across config_dirs(): {"": default, "aws": ...}."""
    found: dict[str, Path] = {}
    for d in reversed(config_dirs()):  # the operator's directory wins
        for path in sorted(d.glob(f"{kind}*.yaml")):
            stem = path.name.removesuffix(".yaml")
            if stem == kind or stem.startswith(f"{kind}."):
                found[stem.removeprefix(kind).lstrip(".")] = path
    return found


def _load(name: str) -> dict:
    return yaml.safe_load(catalog_path(name).read_text())


def models_profile(profile: str | None = None) -> str:
    return (profile if profile is not None else os.environ.get("KUBESAGE_MODELS", "")).strip()


def skus_profile(profile: str | None = None) -> str:
    return (profile if profile is not None else os.environ.get("KUBESAGE_SKUS", "")).strip()


def load_models(profile: str | None = None) -> ModelsConfig:
    """config/models.yaml (Meta) by default; KUBESAGE_MODELS=<name> selects config/models.<name>.yaml."""
    profile = models_profile(profile)
    return ModelsConfig.model_validate(_load(f"models.{profile}.yaml" if profile else "models.yaml"))


def load_skus(profile: str | None = None) -> SkuCatalog:
    """config/skus.yaml (the demo's Azure catalog) by default; KUBESAGE_SKUS=aws|gcp|azure|<name> selects
    config/skus.<name>.yaml, a real cloud's list prices keyed by node.kubernetes.io/instance-type."""
    profile = skus_profile(profile)
    return SkuCatalog.model_validate(_load(f"skus.{profile}.yaml" if profile else "skus.yaml"))


def load_calendar() -> BusinessCalendar:
    """config/calendar.yaml; an absent file means no declared events (history-only forecasting)."""
    path = site_path("calendar.yaml")
    if not path.exists():
        return BusinessCalendar()
    return BusinessCalendar.model_validate(yaml.safe_load(path.read_text()) or {})


class Budget(BaseModel):
    """What a namespace, a team or the whole cluster may cost per month."""

    scope: Literal["cluster", "namespace", "team"]
    name: str = ""  # the namespace or team; empty for the cluster
    monthly_usd: float = Field(gt=0)

    def model_post_init(self, __context) -> None:
        if self.scope != "cluster" and not self.name:
            raise ValueError(f"a {self.scope} budget needs a name")


class CostsConfig(BaseModel):
    """config/costs.yaml: who owns what, which costs are shared, and the budgets. Every field has a default,
    so cost allocation works on a cluster nobody has configured yet."""

    team_label: str = "team"  # pod or namespace label that names the owning team
    namespace_teams: dict[str, str] = Field(default_factory=dict)  # fallback when the label is absent
    shared_namespaces: list[str] = Field(default_factory=lambda: ["kube-system"])
    storage_usd_per_gib_month: float = Field(default=0.08, ge=0)
    budgets: list[Budget] = Field(default_factory=list)
    budget_warn_ratio: float = Field(default=0.8, gt=0, le=1)
    idle_capacity_warn_pct: float = Field(default=35, ge=0, le=100)
    spike_pct: float = Field(default=30, gt=0)  # a day this much above the namespace's usual day is a spike
    spike_min_usd_per_day: float = Field(default=0.5, ge=0)  # ...if it is also at least this many dollars more
    min_finding_usd: float = Field(default=1.0, ge=0)  # findings worth less than this per month are not listed


def load_costs() -> CostsConfig:
    """config/costs.yaml; an absent file means the defaults (no teams, no budgets)."""
    path = site_path("costs.yaml")
    if not path.exists():
        return CostsConfig()
    return CostsConfig.model_validate(yaml.safe_load(path.read_text()) or {})
