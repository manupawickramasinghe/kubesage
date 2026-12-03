#!/usr/bin/env bash
# Render and validate every Kubernetes manifest the repo ships, against the Kubernetes schemas and the CRD
# schemas of Argo CD, Flux, KEDA and the Prometheus Operator (datreeio/CRDs-catalog). No cluster needed.
#   scripts/validate-manifests.sh            needs helm, kubeconform, kubectl (or .bin/kubectl) on PATH
# Used by the `manifests` job in .github/workflows/tests.yml.
set -euo pipefail
cd "$(dirname "$0")/.."
export PATH="$PWD/.bin:$PATH"
KUBESAGE=${KUBESAGE:-.venv/bin/kubesage}
KUBE_VERSION=${KUBE_VERSION:-1.33.0}
OUT=$(mktemp -d)
trap 'rm -rf "$OUT"' EXIT

for values in charts/kubesage/ci/*.yaml; do
  helm template kubesage charts/kubesage -n kubesage -f "$values" > "$OUT/chart-$(basename "$values")"
done
"$KUBESAGE" init "$OUT/init" --cloud aws --namespace shop --vm http://prometheus.monitoring:9090 --helm-values >/dev/null
helm template kubesage charts/kubesage -n kubesage -f "$OUT/init/values.yaml" > "$OUT/chart-init.yaml"
kubectl kustomize deploy/k8s/kubesage > "$OUT/kustomize-kubesage.yaml"
kubectl kustomize deploy/k8s/demo > "$OUT/kustomize-demo.yaml"
kubectl kustomize examples/gitops/kubesage/demo > "$OUT/example-overlay.yaml"
for f in deploy/argocd/*.yaml; do cp "$f" "$OUT/argocd-$(basename "$f")"; done
for f in deploy/flux/*.yaml; do cp "$f" "$OUT/flux-$(basename "$f")"; done
"$KUBESAGE" bootstrap argocd --repo-url https://github.com/example/gitops --namespaces shop,api --install \
  --auto-sync > "$OUT/bootstrap-argocd.yaml"
"$KUBESAGE" bootstrap flux --repo-url https://github.com/example/gitops --namespaces shop,api --install \
  --values "$OUT/init/values.yaml" > "$OUT/bootstrap-flux.yaml"
"$KUBESAGE" bootstrap argocd --install --chart-source oci --chart-version 0.2.0 > "$OUT/bootstrap-argocd-oci.yaml"
"$KUBESAGE" bootstrap flux --install --chart-source oci --chart-version '0.2.x' > "$OUT/bootstrap-flux-oci.yaml"

kubeconform -strict -summary -kubernetes-version "$KUBE_VERSION" \
  -schema-location default \
  -schema-location 'https://raw.githubusercontent.com/datreeio/CRDs-catalog/main/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json' \
  "$OUT"/*.yaml
