# Configuration

## Files

| file | what it sets |
|---|---|
| `config/models.yaml` | default LLM profile (Meta Model API): base URL, key env var, tiers with model, label, prices, max tokens |
| `config/models.<name>.yaml` | other profiles, picked with `KUBESAGE_MODELS=<name>`. `cerebras` ships with the repo. |
| `config/skus.yaml` | the demo's cost model: SKU catalog with Azure-like list prices, reference SKU for unit prices, allocatable fractions, `min_nodes`, the "before" pool, and the node label used for pools |
| `config/skus.<cloud>.yaml` | real-cloud catalogs, picked with `KUBESAGE_SKUS=aws\|gcp\|azure`: on-demand list prices (us-east-1, us-central1, East US) keyed by `node.kubernetes.io/instance-type` |
| `config/calendar.yaml` | the business calendar the forecast reasons about: working hours, sales and holiday events with traffic multipliers and pre-warm minutes. See [calendar.md](calendar.md) |
| `config/costs.yaml` | cost allocation: the team label, namespace-to-team fallbacks, shared namespaces, the storage price, budgets and finding thresholds. Optional. See [costs.md](costs.md) |
| `scripts/versions.sh` | pinned k3d, kubectl, k3s image and KEDA versions, and the cluster name |
| `deploy/k8s/demo/` | the demo workloads and their "before" requests (kustomize) |
| `agents/` | The agent team: `models.yaml` (sizes per profile), `rules/*.txt` (custom rules), one folder per agent. See [agents.md](agents.md). |
| `gitops/` | Desired state the test cases deploy and the Executor edits: `apps/<app>/` and `infra/nodepools.tf` |
| `deploy/alerts/` | vmalert rules and the Alertmanager config for the lab namespace |
| `.env` | API keys. **Gitignored; never commit it.** |

### Your own config directory

`KUBESAGE_CONFIG_DIR` points at a directory holding only what you change. `kubesage init` writes one:

```bash
kubesage init my-kubesage --cloud gcp --tz Europe/London --namespace shop,payments --helm-values
set -a; . my-kubesage/kubesage.env; set +a
kubesage doctor
```

| file | if it's missing from your directory |
|---|---|
| `models*.yaml`, `skus*.yaml` (catalogs) | the built-in copy is used |
| `calendar.yaml`, `costs.yaml` (your business) | nothing is declared: no events, no budgets, no teams. The demo's are **never** used as a fallback, so its Black Friday and budgets can't leak into your reports |

`KUBESAGE_SKUS=<name>` and `KUBESAGE_MODELS=<name>` select `skus.<name>.yaml` and `models.<name>.yaml` from
either directory; yours wins. Node SKUs match the instance-type label case-insensitively and with or without
Azure's `Standard_` prefix, so AKS's `Standard_D4s_v5` finds `D4s_v5` and the other way round.

### A model tier

```yaml
tiers:
  worker:
    label: OSS medium                 # shown in the UI and reports
    model: gpt-oss-120b
    input_per_mtok: 0.35              # USD per 1M input tokens
    cached_input_per_mtok: 0.35       # optional
    output_per_mtok: 0.75
    max_output_tokens: 6000
    extra_body: {reasoning_effort: medium}   # passed through to the provider
```

The three tier keys are fixed: `triage`, `worker`, `strategist`. Any OpenAI-compatible `/chat/completions`
endpoint works. The client asks for `response_format: json_object`, retries 429/5xx up to 4 times (honouring
`Retry-After`), and retries a schema-invalid answer once.

### The cost model

```yaml
pricing_reference: D4s_v5       # unit prices per core-hour and GiB-hour come from this SKU
cpu_to_gib_cost_ratio: 7.5      # 1 vCPU costs as much as 7.5 GiB
allocatable_cpu: 0.90           # share of a node pods can request
allocatable_mem: 0.80
min_nodes: 1                    # the demo runs on one worker at a time
current_pool: {sku: D8s_v5, nodes: 1}   # the "before" pool: the 8600G desktop
node_label: kubesage.io/sku     # migrations target nodes with this label = chosen SKU
```

Real machines are mapped to pools by that label: the desktop is `D8s_v5`, set by `cluster-up.sh` from
`current_pool`. The laptop is `F8s_v2`, the default in `join-node.sh`, being the closest catalog SKU to 8
threads and 14 GiB.

## Environment variables

| variable | used by | meaning |
|---|---|---|
| `CEREBRAS_API_KEY` | Cerebras profile | API key (keep it in `.env`) |
| `MODEL_API_KEY` | default Meta profile | API key |
| `KUBESAGE_MODELS` | analyze, serve | profile name: loads `config/models.<name>.yaml` |
| `KUBESAGE_VM_URL` | all metric commands | Prometheus/VictoriaMetrics URL, default `http://localhost:8428` |
| `KUBESAGE_TZ` | all metric commands | timezone for daily patterns and cron triggers, default `Asia/Colombo` |
| `KUBESAGE_CONFIG_DIR` | all | your config directory; catalogs fall back to the built-in ones (see above) |
| `KUBESAGE_SKUS` | all | price catalog profile: loads `skus.<name>.yaml` (`aws`, `gcp`, `azure` ship) |
| `KUBESAGE_NAMESPACE` | metric commands, doctor, the CronJob | default `--namespace`: one, several comma-separated, or `*` for all |
| `KUBESAGE_DAYS`, `KUBESAGE_MODE`, `KUBESAGE_OUT_DIR` | metric commands, analyze, serve | defaults for `--days`, `--mode`, `--out-dir` |
| `KUBESAGE_LISTEN_HOST`, `KUBESAGE_LISTEN_PORT` | serve | defaults for `--host`, `--port`. Not `KUBESAGE_PORT`: Kubernetes injects that name next to a Service called `kubesage` |
| `KUBESAGE_GITOPS_REPO`, `KUBESAGE_GITOPS_PATH`, `KUBESAGE_KUSTOMIZE_BASE` | gitops, serve | defaults for `--repo`, `--path` (`kubesage/{namespace}`) and `--kustomize-base` |
| `KUBESAGE_GITOPS_REPO_URL`, `KUBESAGE_GITOPS_BASE_BRANCH`, `KUBESAGE_GITOPS_OPEN_PR` | the in-cluster CronJob, bootstrap | what `scripts/in-cluster-analyze.sh` clones, branches from, and whether it opens a pull request |
| `KUBESAGE_GIT_TOKEN`, `KUBESAGE_GIT_USERNAME` | gitops `--open-pr`, the CronJob | HTTPS token for pushes and the pull-request API (GitHub, GitLab, Gitea/Forgejo); username sent with it, default `x-access-token` |
| `KUBESAGE_GIT_PROVIDER`, `KUBESAGE_GIT_API_URL` | gitops `--open-pr` | `github\|gitlab\|gitea` and the API base, when the remote's host doesn't say (a self-hosted forge) |
| `KUBESAGE_GIT_SSH_KEY`, `KUBESAGE_GIT_KNOWN_HOSTS` | the CronJob | deploy key and pinned host keys (default `/secrets/git/ssh-privatekey`, `/secrets/git/known_hosts`) |
| `KUBESAGE_PROM_*` | everything that reads metrics | how to reach an authenticated endpoint; see [Reaching your metrics](#reaching-your-metrics) |
| `KUBESAGE_KUBESTATS` | serve | `off` stops the local-cluster disk exporter (the image and the chart turn it off) |
| `KUBECONFIG` | apply, serve, scripts | default `.bin/kubeconfig` |
| `NODE_IP` | `cluster-up.sh` | make the cluster joinable from the LAN on this IP (see [cluster.md](cluster.md)) |
| `TWO_NODE`, `CHEAP_SKU` | `cluster-up.sh` | single-host alternative: a second k3d container labelled `CHEAP_SKU` |
| `SUDO_PASSWORD` | `join-node.sh`, `leave-node.sh` | remote sudo password. Prompted for when unset; sent over SSH stdin only. |
| `VM_CONTAINER` | `live-up.sh` | VictoriaMetrics container name, default `kubesage-victoriametrics-1` |
| `KUBESAGE_AGENTS_DIR` | serve, agents | alternative `agents/` folder |
| `KUBESAGE_AGENTS_BASE` | serve, agents | the branch Executor branches start from (default the executor's `settings.base_branch`, `main`) |
| `KUBESAGE_ALERTMANAGER_URL` | serve, agents | default `http://localhost:9193` |
| `KUBESAGE_RING`, `KUBESAGE_RING_MB` | serve, ring, tmux | the RAM ring's path (default `/dev/shm/kubesage-ring`) and size in MiB (default 500). It is never made bigger than half the free space where it lives: a container's `/dev/shm` is 64 MiB, and an oversized sparse ring would crash the server with SIGBUS once it filled up |
| `KUBESAGE_EXECUTOR_SSH_KEY` | agents (Executor) | path to a deploy-key private key **outside** the repo for the Executor's git pushes; validated before use (in-repo, missing, `.pub` or world-readable keys are refused). Unset: the operator's SSH agent. See [agents.md](agents.md) |
| `KUBESAGE_GIT_USER_NAME`, `KUBESAGE_GIT_USER_EMAIL` | agents (Executor), in-cluster analysis | the author of KubeSage's commits where git has no identity configured (a container, a CI runner). Default `KubeSage Executor <kubesage@localhost>`. A configured `user.name` / `user.email` is used as it is |
| `KUBECTL` | apply, serve | kubectl binary; default `.bin/kubectl` if present, else `kubectl` on PATH |
| `GH_TOKEN` | agents (Executor PRs) | GitHub CLI token for opening PRs without an interactive `gh auth login` |
| `BIND_ADDR` | docker compose | `127.0.0.1` (default) or `0.0.0.0` to reach Grafana/VictoriaMetrics from another machine |
| `GRAFANA_ADMIN_PASSWORD` | docker compose | Grafana admin password, default `admin` — change it if you bind beyond localhost |

Running on your own machine/cluster for the first time? [getting-started.md](getting-started.md)
walks the three paths (no key, your key, your cluster) in order.

## Reaching your metrics

Any Prometheus-compatible query API works: Prometheus, VictoriaMetrics, Thanos Query, Mimir or Cortex
(`.../prometheus`), Grafana Cloud. Set the URL with `KUBESAGE_VM_URL` (or `--vm`), and the rest here. They
apply to the CLI, the web UI, the agent team and the in-cluster CronJob alike; secrets never reach a run's
`trace.json`.

| variable | what |
|---|---|
| `KUBESAGE_PROM_BEARER_TOKEN` | a bearer token |
| `KUBESAGE_PROM_BEARER_TOKEN_FILE` | a file holding one, read on every query (a rotating ServiceAccount token, e.g. OpenShift's thanos-querier) |
| `KUBESAGE_PROM_BASIC_AUTH_USER`, `KUBESAGE_PROM_BASIC_AUTH_PASSWORD` (or `_PASSWORD_FILE`) | basic auth (Grafana Cloud: instance ID and an access token) |
| `KUBESAGE_PROM_HEADERS` | extra headers as `Name=value`, comma- or newline-separated, e.g. `X-Scope-OrgID=team-a` for a Mimir tenant |
| `KUBESAGE_PROM_CA_FILE` | a CA bundle for a private certificate authority |
| `KUBESAGE_PROM_CERT_FILE`, `KUBESAGE_PROM_KEY_FILE` | a client certificate (mutual TLS) |
| `KUBESAGE_PROM_INSECURE_SKIP_VERIFY=true` | skip certificate checks; a lab only |

`kubesage doctor` shows which of these are in force (never their values) and whether the endpoint answers.

## CLI flags shared by `stats`, `analyze`, `serve`, `simulate`

`--vm`, `--namespace` (default `demo`; several comma-separated, or `-A` for all), `--tz`, `--days` (default 30).
Each defaults from the environment variable in the table above, so a `.env` file, a container or the chart sets
every command at once. `analyze`/`serve` also take
`--mode auto|mock|live` (auto means live when the profile's key variable is set) and `--out-dir` (default `out`).
`serve` adds `--host`, `--port` (8600), `--gitops-repo`, `--gitops-base`, `--gitops-path`.

## Secrets

- API keys live only in `.env` (mode 600, gitignored). The repo is public.
- The laptop's sudo password is never stored. `join-node.sh` prompts for it, or reads it from the environment
  for one command.
- The k3s join token stays on the desktop (inside the k3d container) and in the laptop's root-only
  `/etc/systemd/system/k3s-agent.service.env`.
