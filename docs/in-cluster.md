# Running KubeSage in your cluster

KubeSage can run on an operator's machine, outside the cluster, or in it as a container. In the cluster it has
**read-only** access: the pod can look and propose, never touch. Changes flow through Git, and Argo CD or Flux
applies them after a person merges. [gitops.md](gitops.md) walks the whole loop; this page is what runs where.

## What runs where

| piece | kind | what it does |
|---|---|---|
| Control Center | `Deployment` + `Service` (port 8600) | The dashboard. Analyze writes runs to a small PVC (`/app/out`). Apply cannot write to the cluster: the ServiceAccount has no write verbs, by design. |
| Scheduled analysis | `CronJob` (Mondays 06:15, edit freely) | `kubesage doctor`, then `kubesage analyze` against live metrics; with `analysis.gitops` on, `kubesage gitops` commits one overlay per namespace to a new branch of your GitOps repo and, if asked, opens a pull request. |
| Budget check (optional) | `CronJob` (daily) | `kubesage budgets`: the Job fails when a budget in `costs.yaml` is over, so your failed-Job alert fires. |
| Argo CD or Flux | your existing install | Installs KubeSage from the chart, and applies the overlays from your GitOps repo **after a human merges the branch**. Merging is the apply. |

## Install

The Helm chart is the configurable way; `kubesage bootstrap argocd|flux --install` wraps it for a controller.

```bash
kubesage init my-kubesage --cloud aws --tz Europe/London --namespace shop --helm-values   # optional
helm install kubesage charts/kubesage -n kubesage --create-namespace -f my-kubesage/values.yaml
kubectl -n kubesage exec deploy/kubesage -- kubesage doctor
```

The image is `ghcr.io/manupawickramasinghe/kubesage`, built for amd64 and arm64 by
`.github/workflows/image.yml` (`:main` follows the main branch, version tags follow releases). Plain
manifests without Helm are in `deploy/k8s/kubesage` (`kubectl apply -k`, after editing the `EDIT` markers).

## Configuration in the cluster

- **Metrics:** `metrics.url` (default `http://prometheus-operated.monitoring.svc:9090`, the Prometheus
  Operator's service). Bearer token, basic auth, tenant headers and TLS are values too; see
  [configuration.md](configuration.md#reaching-your-metrics).
- **Your files:** `config.files` becomes a ConfigMap mounted as `KUBESAGE_CONFIG_DIR`. Prices you leave out
  come from the image (`skusProfile: aws|gcp|azure`); the calendar and the costs file never do, so the demo
  shop's sales and budgets stay out of your cluster.
- **Secrets:** the chart's Secret (or `secrets.existingSecret`) holds `API_TOKEN`, `MODEL_API_KEY`,
  `PROM_BEARER_TOKEN` and `PROM_BASIC_AUTH_PASSWORD`. Under Argo CD use an existing Secret; see
  [gitops.md](gitops.md#1-install-kubesage).

## Why git-only writes

The pod holds an LLM API key and runs model-influenced code. Read-only RBAC (`get/list/watch`) means a
compromised or confused pod can leak a report, not resize your cluster. Argo CD or Flux plus a human merge
remain the only write path, exactly as on a laptop: the Executor's pull-request model, generalized.

Inside a pod KubeSage builds its kubectl configuration from the mounted ServiceAccount token (kubectl doesn't
on its own), and `enableServiceLinks: false` keeps Kubernetes from injecting `KUBESAGE_PORT=tcp://...` into a
pod next to a Service named `kubesage`.

## Limits, honestly

- The in-cluster UI's live views need the read RBAC above; the agent team and Apply actions that write are
  laptop/GitOps flows, not pod flows.
- A live analysis costs one Analyze per run (Meta Muse: ~\$0.27, measured in November 2026 at the prices in
  `config/models.yaml`); without a key it runs in the labelled mock mode for \$0.
- Dated events (Black Friday) are cron triggers on the workload's ScaledObject, so the controller applies them
  with the rest of the overlay and nothing extra runs in the cluster.
- The analysis CronJob reads its git key as uid 10001 through `fsGroup`; keep `defaultMode: 0440` on the key's
  Secret volume (the chart does), or `git clone` fails with a permissions error.
