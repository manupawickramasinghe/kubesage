# KubeSage in a container: the FinOps pipeline + Control Center, for running in-cluster (the Helm chart in
# charts/kubesage, or deploy/k8s/kubesage) or anywhere Docker runs. Published for amd64 and arm64 as
# ghcr.io/manupawickramasinghe/kubesage by .github/workflows/image.yml.
# Build:  docker build -t kubesage:dev .
# Run UI: docker run -p 127.0.0.1:8600:8600 -e KUBESAGE_API_TOKEN=... -e KUBESAGE_VM_URL=http://prom:9090 kubesage:dev
# Check:  docker run --rm -e KUBESAGE_VM_URL=http://prom:9090 kubesage:dev doctor --no-cluster
FROM python:3.12-slim

ARG KUBECTL_VERSION=v1.36.4
ARG TARGETARCH
ARG VERSION=dev
LABEL org.opencontainers.image.title="KubeSage" \
      org.opencontainers.image.description="AI FinOps and SRE agent for Kubernetes: cost allocation, right-sizing, KEDA autoscaling, GitOps overlays" \
      org.opencontainers.image.source="https://github.com/manupawickramasinghe/kubesage" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.version="${VERSION}"

# git + ssh: the GitOps flow clones, commits and pushes from inside the container.
RUN apt-get update \
 && apt-get install -y --no-install-recommends git openssh-client ca-certificates curl \
 && rm -rf /var/lib/apt/lists/* \
 && curl -fsSL -o /usr/local/bin/kubectl "https://dl.k8s.io/release/${KUBECTL_VERSION}/bin/linux/${TARGETARCH:-amd64}/kubectl" \
 && chmod +x /usr/local/bin/kubectl

WORKDIR /app
COPY . .
# Editable install on purpose: kubesage/web/server.py resolves dashboard/, config/ and
# agents/ relative to the source tree, so the package must stay at /app/kubesage.
RUN pip install --no-cache-dir -e . \
 && useradd --uid 10001 --create-home kubesage \
 && mkdir -p /app/out && chown -R kubesage:kubesage /app

USER kubesage
# The log ring on /tmp, not /dev/shm (64 MiB in a container), and no local-cluster disk exporter: in a
# container KubeSage reads its cluster, it doesn't feed its metrics database.
ENV PYTHONUNBUFFERED=1 KUBESAGE_CONFIG_DIR=/app/config KUBESAGE_RING=/tmp/kubesage-ring KUBESAGE_RING_MB=32 \
    KUBESAGE_KUBESTATS=off
EXPOSE 8600
ENTRYPOINT ["kubesage"]
CMD ["serve", "--host", "0.0.0.0", "--port", "8600"]
