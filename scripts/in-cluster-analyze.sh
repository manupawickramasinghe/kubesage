#!/bin/sh
# In-cluster CronJob entrypoint (Helm chart charts/kubesage, or deploy/k8s/kubesage/cronjob.yaml): check the
# setup, analyze, and, when a GitOps repo is configured, commit the result to it as kustomize overlays on a new
# branch (and open a pull request when asked). Argo CD or Flux never sees the run until a human merges it:
# merging is the apply. KubeSage itself writes nothing to the cluster API (its ServiceAccount is read-only).
#
# Environment (the chart sets all of it):
#   KUBESAGE_VM_URL               metrics URL (required); KUBESAGE_PROM_* for auth, see docs/configuration.md
#   KUBESAGE_NAMESPACE            namespaces, comma-separated, or * (KUBESAGE_TARGET_NAMESPACE still works)
#   KUBESAGE_GITOPS_REPO_URL      ssh/https/any git URL; empty: analyze and print the report only
#   KUBESAGE_GITOPS_BASE_BRANCH   branch to start from (default: the repo's default branch)
#   KUBESAGE_GITOPS_PATH          overlay directory, {namespace} replaced (default kubesage/{namespace})
#   KUBESAGE_KUSTOMIZE_BASE       base relative to the overlay (default ../../apps/{namespace})
#   KUBESAGE_GITOPS_OPEN_PR=true  open a pull/merge request (needs KUBESAGE_GIT_TOKEN)
#   KUBESAGE_GIT_SSH_KEY          private key file (default /secrets/git/ssh-privatekey, used when present)
#   KUBESAGE_GIT_KNOWN_HOSTS      pinned known_hosts file; without it the first host key is trusted
#   KUBESAGE_GIT_TOKEN            HTTPS token (with KUBESAGE_GIT_USERNAME, default x-access-token)
set -eu

: "${KUBESAGE_VM_URL:?set KUBESAGE_VM_URL (Prometheus/VictoriaMetrics reachable from the pod)}"
export KUBESAGE_NAMESPACE="${KUBESAGE_NAMESPACE:-${KUBESAGE_TARGET_NAMESPACE:-demo}}"
OUT_DIR="${KUBESAGE_OUT_DIR:-/tmp/out}"
REPO_URL="${KUBESAGE_GITOPS_REPO_URL:-}"

echo "== kubesage doctor"
# Fails fast on what would sink the analysis anyway (no metrics, a broken config file); warnings only print.
kubesage doctor --no-cluster

echo "== kubesage analyze (namespaces: $KUBESAGE_NAMESPACE)"
kubesage analyze --out-dir "$OUT_DIR"

if [ -z "$REPO_URL" ]; then
  echo "No KUBESAGE_GITOPS_REPO_URL: nothing committed. The report is above; set analysis.gitops in the chart to"
  echo "get every run as a branch (and pull request) in your GitOps repo."
  exit 0
fi

git config --global user.name "${KUBESAGE_GIT_USER_NAME:-KubeSage}"
git config --global user.email "${KUBESAGE_GIT_USER_EMAIL:-kubesage@localhost}"
git config --global --add safe.directory /tmp/gitops-repo

SSH_KEY="${KUBESAGE_GIT_SSH_KEY:-/secrets/git/ssh-privatekey}"
if [ -r "$SSH_KEY" ]; then
  KNOWN_HOSTS="${KUBESAGE_GIT_KNOWN_HOSTS:-/secrets/git/known_hosts}"
  if [ -r "$KNOWN_HOSTS" ]; then
    HOSTS="-o UserKnownHostsFile=$KNOWN_HOSTS -o StrictHostKeyChecking=yes"
  else
    HOSTS="-o StrictHostKeyChecking=accept-new"
  fi
  export GIT_SSH_COMMAND="ssh -i $SSH_KEY -o IdentitiesOnly=yes $HOSTS"
fi
if [ -n "${KUBESAGE_GIT_TOKEN:-}" ]; then
  # The token never lands in a URL, a file or the process list: git asks this helper, which reads the env
  # when git runs it, hence the single quotes.
  # shellcheck disable=SC2016
  git config --global credential.helper \
    '!f() { echo "username=${KUBESAGE_GIT_USERNAME:-x-access-token}"; echo "password=${KUBESAGE_GIT_TOKEN}"; }; f'
fi

if [ -n "${KUBESAGE_GITOPS_BASE_BRANCH:-}" ]; then
  git clone --quiet --branch "$KUBESAGE_GITOPS_BASE_BRANCH" "$REPO_URL" /tmp/gitops-repo
else
  git clone --quiet "$REPO_URL" /tmp/gitops-repo
fi

PUSH="--push"
case "${KUBESAGE_GITOPS_OPEN_PR:-false}" in
  true|1|yes) PUSH="--open-pr" ;;
esac
# Defaults through variables: a literal } inside ${VAR:-...} would end the expansion early.
DEFAULT_PATH='kubesage/{namespace}'
DEFAULT_BASE='../../apps/{namespace}'
kubesage gitops --repo /tmp/gitops-repo \
  --path "${KUBESAGE_GITOPS_PATH:-$DEFAULT_PATH}" \
  --kustomize-base "${KUBESAGE_KUSTOMIZE_BASE:-$DEFAULT_BASE}" \
  --out-dir "$OUT_DIR" "$PUSH"
echo "Merge the branch (or its pull request) to let Argo CD or Flux apply it."
