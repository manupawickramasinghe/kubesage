# KubeSage Helm chart

KubeSage in your cluster with **read-only** access: the Control Center (web UI), a weekly right-sizing job
and, optionally, a daily budget check. Every change it proposes reaches the cluster as a Git commit that
Argo CD or Flux applies after a person merges it. See [docs/gitops.md](../../docs/gitops.md) for the whole
loop and [docs/in-cluster.md](../../docs/in-cluster.md) for what runs where.

## Install

```bash
# Values for your cloud, timezone, metrics and namespaces (optional; every value has a default):
kubesage init my-kubesage --cloud aws --tz Europe/London --namespace shop,payments \
  --vm http://prometheus-operated.monitoring.svc:9090 --helm-values

helm install kubesage charts/kubesage -n kubesage --create-namespace -f my-kubesage/values.yaml
kubectl -n kubesage exec deploy/kubesage -- kubesage doctor     # metrics, series, prices, model key
```

After a release tag the chart is also published as `oci://ghcr.io/manupawickramasinghe/charts/kubesage`.
Argo CD and Flux install it with `kubesage bootstrap argocd|flux --install` (or the ready-made
[deploy/argocd/kubesage.yaml](../../deploy/argocd/kubesage.yaml) / [deploy/flux/kubesage.yaml](../../deploy/flux/kubesage.yaml)).

## Values

| value | default | meaning |
|---|---|---|
| `metrics.url` | `http://prometheus-operated.monitoring.svc:9090` | Prometheus-compatible query URL (Prometheus, VictoriaMetrics, Thanos, Mimir, Grafana Cloud) |
| `metrics.auth.bearerToken` / `bearerTokenFile` | `""` | bearer token (kept in the Secret), or a file in the pod re-read per query |
| `metrics.auth.basicAuth.username` / `password` | `""` | basic auth; the password is kept in the Secret |
| `metrics.headers` | `{}` | extra headers, e.g. `{X-Scope-OrgID: team-a}` for a Mimir/Cortex tenant |
| `metrics.tls.secretName`, `clientCert`, `insecureSkipVerify` | `""`, `false`, `false` | CA (and client certificate) from a Secret with `ca.crt` (`tls.crt`, `tls.key`) |
| `timezone` | `UTC` | your users' timezone: daily peaks, working hours and KEDA cron windows |
| `namespaces` | `[]` | namespaces to right-size; empty = all but `shared_namespaces` |
| `historyDays` | `30` | history to read |
| `skusProfile` | `""` | `aws`, `gcp` or `azure` list prices keyed by `node.kubernetes.io/instance-type`; empty = the demo catalog |
| `modelsProfile` | `""` | `""` (Meta Muse), `cerebras`, or a `models.<name>.yaml` you add in `config.files` |
| `mode` | `auto` | `auto` calls the model when its key is set, `mock` never, `live` always |
| `config.files` | `{}` | your `calendar.yaml`, `costs.yaml`, `skus.yaml`, `models*.yaml`; catalogs you leave out come from the image, the calendar and costs never do |
| `secrets.create` / `existingSecret` | `true` / `""` | the Secret with `API_TOKEN`, `MODEL_API_KEY`, `PROM_BEARER_TOKEN`, `PROM_BASIC_AUTH_PASSWORD` |
| `secrets.apiToken` | `""` | gates `/api/*` and `/metrics`; generated once and kept across upgrades (not under Argo CD, see below) |
| `secrets.modelApiKey`, `modelApiKeyEnv` | `""`, `MODEL_API_KEY` | the LLM key and the variable the profile reads (`CEREBRAS_API_KEY` for `cerebras`) |
| `ui.enabled`, `ui.replicas`, `ui.resources` | `true`, `1` | the Control Center |
| `ui.service.*`, `ui.ingress.*` | ClusterIP 8600, off | how to reach it |
| `ui.persistence.*` | on, 1Gi RWO | analysis runs survive restarts |
| `analysis.enabled`, `schedule`, `timeZone`, `suspend` | `true`, `15 6 * * 1`, `""`, `false` | the right-sizing CronJob |
| `analysis.gitops.enabled`, `repoUrl`, `baseBranch` | `false`, `""`, `""` | commit each run to your GitOps repo on a new branch |
| `analysis.gitops.path`, `kustomizeBase` | `kubesage/{namespace}`, `../../apps/{namespace}` | overlay directory per namespace and the base it patches |
| `analysis.gitops.openPr`, `provider`, `apiUrl` | `false`, `""`, `""` | open a pull/merge request (GitHub, GitLab, Gitea/Forgejo) |
| `analysis.gitops.auth.sshKeySecret` | `""` | Secret with `ssh-privatekey` (a write deploy key) and optionally `known_hosts` |
| `analysis.gitops.auth.tokenSecret`, `tokenKey`, `username` | `""`, `token`, `x-access-token` | HTTPS token, also used to open pull requests |
| `analysis.gitops.author.*` | `KubeSage <kubesage@localhost>` | commit author |
| `budgets.enabled`, `schedule` | `false`, `0 7 * * *` | daily `kubesage budgets`: the Job fails when a budget is over |
| `serviceAccount.*`, `rbac.create` | created | read-only ClusterRole (`get/list/watch`) |
| `serviceMonitor.enabled` | `false` | Prometheus Operator scrape of `/metrics` with the API token |
| `networkPolicy.enabled`, `ingressFrom` | `false`, `[]` | restrict who reaches the UI |
| `image.repository`, `tag`, `digest` | `ghcr.io/manupawickramasinghe/kubesage`, appVersion | `tag: main` follows the main branch |
| `podSecurityContext`, `securityContext` | non-root 10001, read-only root, no capabilities | |
| `nodeSelector`, `tolerations`, `affinity`, `priorityClassName`, `podAnnotations`, `podLabels` | | scheduling |
| `extraEnv`, `extraEnvFrom`, `extraVolumes`, `extraVolumeMounts` | | anything else, on every container |

`values.schema.json` rejects unknown keys and wrong types at `helm install` time, so a typo such as
`namespace:` for `namespaces:` fails loudly instead of being ignored.

## Argo CD and the API token

Argo CD renders charts with `helm template`, without cluster access, so a token the chart generates would
change on every refresh and the app would never settle. Under Argo CD, set `secrets.create: false` and
`secrets.existingSecret`, and create that Secret yourself or through Sealed Secrets, External Secrets or
SOPS. `kubesage bootstrap argocd --install` does this for you. Flux runs Helm itself, so the generated token
is kept there.

## Checking a change to the chart

```bash
make lint-chart                     # helm lint + render every ci/*.yaml value set
scripts/validate-manifests.sh       # kubeconform with the Kubernetes, Argo CD, Flux, KEDA, Prometheus Operator schemas
HELM=$(command -v helm) .venv/bin/python -m pytest tests/test_chart.py
```
