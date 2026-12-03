# KubeSage with Argo CD and Flux

KubeSage never writes to your cluster from inside it. It proposes; Git records; your GitOps controller applies:

```mermaid
flowchart LR
    M[(Prometheus /<br>VictoriaMetrics)] -->|read| J[KubeSage analysis<br>CronJob]
    J -->|branch + pull request<br>kubesage/&lt;ns&gt;/| G[(your GitOps repo)]
    H((a person)) -->|reviews REPORT.md,<br>merges| G
    G -->|Argo CD or Flux| C[cluster:<br>Deployments, ScaledObjects]
    C -->|KEDA scales| C
```

Two things are wired to the controller: **KubeSage itself** (a Helm chart) and **the overlays it commits**
(kustomize, one directory per namespace). `kubesage bootstrap argocd|flux` prints both; the files in
[deploy/argocd](../deploy/argocd) and [deploy/flux](../deploy/flux) are its output for this repo.

## 1. Install KubeSage

Pick one. Each gives the same objects: a read-only ServiceAccount, the Control Center, the weekly analysis
CronJob (and, if you turn it on, a daily budget check). See [charts/kubesage/README.md](../charts/kubesage/README.md)
for every value.

**Helm:**

```bash
kubesage init my-kubesage --cloud aws --tz Europe/London --namespace shop,payments \
  --vm http://prometheus-operated.monitoring.svc:9090 --helm-values
helm install kubesage charts/kubesage -n kubesage --create-namespace -f my-kubesage/values.yaml
```

**Argo CD:**

```bash
kubectl create namespace kubesage
kubectl -n kubesage create secret generic kubesage-secrets \
  --from-literal=API_TOKEN="$(openssl rand -hex 24)" --from-literal=MODEL_API_KEY='...'   # key optional
kubesage bootstrap argocd --install --values my-kubesage/values.yaml | kubectl apply -f -
```

Argo CD renders charts without cluster access, so a token the chart generated would change on every refresh
and the app would never settle. The Argo CD output therefore sets `secrets.create: false` and
`existingSecret: kubesage-secrets`: create it as above, or manage it with Sealed Secrets, External Secrets or
SOPS. On **Argo CD core** (no API server) create the `default` AppProject yourself; the full install creates it.

**Flux:**

```bash
kubesage bootstrap flux --install --values my-kubesage/values.yaml | kubectl apply -f -
```

Flux runs Helm itself, so the chart can generate and keep the API token. Read it with
`kubectl -n kubesage get secret kubesage -o jsonpath='{.data.API_TOKEN}' | base64 -d`.

**Where the chart comes from.** `--chart-source git` (the default) reads `charts/kubesage` from this repository
at `--chart-revision`; it works before any release, but the repository also carries the demo video, so the
GitRepository gets a 5-minute clone timeout. After a release tag, `--chart-source oci --chart-version 0.2.x`
installs the published chart from `oci://ghcr.io/manupawickramasinghe/charts/kubesage` instead: a few
kilobytes. For Argo CD that output also declares the OCI registry as a repository.

**Plain manifests:** `kubectl apply -k deploy/k8s/kubesage` (edit the `EDIT` markers first). Argo CD and Flux
can point at that path too.

Then check it from the inside:

```bash
kubectl -n kubesage exec deploy/kubesage -- kubesage doctor
```

## 2. Let the analysis commit to your GitOps repo

```yaml
# values.yaml
namespaces: [shop, payments]
analysis:
  schedule: "15 6 * * 1"
  gitops:
    enabled: true
    repoUrl: git@github.com:you/gitops.git      # or https://...
    path: kubesage/{namespace}                  # one overlay per namespace
    kustomizeBase: ../../apps/{namespace}       # the base each overlay patches, relative to it
    openPr: true                                # needs auth.tokenSecret
    auth:
      sshKeySecret: kubesage-git-key            # ssh-privatekey (+ known_hosts to pin the host key)
      tokenSecret: kubesage-git-token           # token: HTTPS pushes and the pull-request API
```

| auth | Secret keys | notes |
|---|---|---|
| SSH deploy key | `ssh-privatekey`, optional `known_hosts` | Without `known_hosts` the first host key is trusted (`accept-new`); with it, only that key. |
| HTTPS token | `token` (key name: `auth.tokenKey`) | Handed to git through a credential helper, never written into a URL or file. `auth.username` is sent with it (`x-access-token`; GitLab OAuth tokens want `oauth2`). |

**Pull requests** open through the forge's API when a token is set: GitHub (and GitHub Enterprise at
`/api/v3`), GitLab (`/api/v4`, merge requests) and Gitea/Forgejo (`/api/v1`). The forge is read from the
remote's host; set `analysis.gitops.provider` and `apiUrl` for a self-hosted one with another name. On a
laptop without a token, `kubesage gitops --open-pr` uses `gh` instead.

Each run is one branch, `kubesage/rightsize-<run>`, with one commit holding every namespace's overlay:

```text
kubesage/shop/kustomization.yaml       resources: [../../apps/shop, *.keda.yaml]; patches: [*.patch.yaml, ...]
kubesage/shop/checkout.patch.yaml      new requests and limits (strategic merge)
kubesage/shop/checkout.keda.yaml       ScaledObject: cron windows for known peaks, CPU for surprises
kubesage/shop/checkout.migrate.yaml    nodeSelector for a cheaper machine type (only when the plan moves pools)
kubesage/shop/REPORT.md                what changed, why, the dollars, and what to do before merging
```

[examples/gitops](../examples/gitops) is a complete example: a base and an overlay generated by
`kubesage gitops`.

## 3. Apply the overlays: point the controller at them

An overlay **includes** its base, so it replaces whatever applied the base until now. Point your existing
Application or Kustomization at `kubesage/<namespace>` instead of `apps/<namespace>`; don't add a second owner
of the same objects. For a new setup, `bootstrap` prints them:

```bash
# Argo CD: one Application per namespace...
kubesage bootstrap argocd --repo-url https://github.com/you/gitops --namespaces shop,payments
# ...or one ApplicationSet that picks up every kubesage/<namespace> directory as it appears
kubesage bootstrap argocd --repo-url https://github.com/you/gitops --appset --auto-sync

# Flux: a GitRepository and one Kustomization per namespace
kubesage bootstrap flux --repo-url ssh://git@github.com/you/gitops --secret-ref gitops-auth --namespaces shop,payments
```

What the generated objects do, and why:

| | Argo CD | Flux |
|---|---|---|
| apply mode | `ServerSideApply=true` | server-side apply (always) |
| ordering | ScaledObjects carry `argocd.argoproj.io/sync-wave: "1"`, so the Deployments' new requests land first (the order `kubesage apply` uses) | applied together; KEDA reconciles after |
| replicas | the overlay sets `spec.replicas: null` on every workload a ScaledObject scales, so Git and KEDA's HPA never fight | same |
| pruning | off unless `--prune` (Argo CD's convention) | on unless `--no-prune` (Flux's convention) |
| syncing | on a click unless `--auto-sync` | every `--interval` |

### Before merging: hand `spec.replicas` to KEDA

When a workload moves from a replica count in Git to a ScaledObject, the controller stops setting
`spec.replicas`. Under server-side apply it was the field's only owner, so Kubernetes **removes** the field and
the Deployment falls back to 1 replica until KEDA's HPA scales it up again. We saw exactly this under Flux:
"Scaled down replica set checkout-web from 3 to 1", two pods deleted, the HPA back to its minimum a second later.

Every KubeSage branch's `REPORT.md` lists the fix for its workloads, one command each, to run once before
merging:

```bash
kubectl apply --server-side --field-manager=kubesage-handover --validate=false -f - <<'EOF'
{apiVersion: apps/v1, kind: Deployment, metadata: {name: checkout-web, namespace: demo}, spec: {replicas: 3}}
EOF
```

A second manager now co-owns the count, so it survives the controller letting go. With it, the same switch
rolled checkout-web 3 → 3 (new pods surged in one at a time) and nothing was cut. Workloads that run one pod
are left out: a reset to 1 changes nothing for them.

### Things the controller can't fix for you

- **KEDA must be installed** before ScaledObjects arrive (`kubesage doctor` checks).
- **An HPA already in your base** conflicts with KEDA's: KEDA refuses to scale a workload another HPA owns.
  Delete it from the base in the same pull request.
- **A node-pool move** (`*.migrate.yaml`) pins pods to `node.kubernetes.io/instance-type` (or your catalog's
  `node_label`) of the new machine type. Provision that pool before merging, or drop those files and their
  `patches:` entries from the branch.

## Verified on a real cluster (3–4 December 2026)

A k3d cluster (Kubernetes v1.36.4, k3s) with KEDA 2.21.1, an in-cluster VictoriaMetrics holding 30 days of
simulated history, and a git server inside the cluster, everything generated by `kubesage bootstrap`:

| check | Flux 2.10.1 | Argo CD 3.6.4 (core) |
|---|---|---|
| KubeSage installed from the chart (HelmRelease / Application) | Ready | Synced/Healthy in ~30 s; still Synced after three hard refreshes |
| `kubesage doctor` inside the pod | metrics, series, API server, KEDA and the controller all found | same |
| API token (`/api/*` without it) | 401 | — |
| Analysis CronJob, run by hand | doctor → analyze → commit and push of `kubesage/rightsize-<run>` to the gitops repo | — |
| Overlay applied after the merge | Kustomization Ready; 3 ScaledObjects and their HPAs | ApplicationSet created `kubesage-demo`; ScaledObjects after the Deployments (wave 1) |
| KEDA changes replicas (auth-api 1 → 2) | no fight | app stays Synced/Healthy |
| Switch from base to overlay without the hand-over | checkout-web 3 → **1** → 2, two pods deleted | — |
| ... with the hand-over from REPORT.md | 3 → 3, rolling update only | — |

Not covered: opening pull requests against a real forge (the forge calls are unit-tested against recorded
request shapes for GitHub, GitLab and Gitea), the published OCI chart (it exists after the first release tag),
and a cloud cluster with real instance types.
