# A GitOps repo with KubeSage in it

The layout `kubesage gitops` (and the in-cluster CronJob) expects, with the demo shop standing in for your app:

```text
apps/demo/                  your app's manifests: the base. Here it reuses deploy/k8s/demo.
kubesage/demo/              what KubeSage commits, one directory per namespace:
  kustomization.yaml          resources: [../../apps/demo, *.keda.yaml]; patches: [*.patch.yaml]
  *.patch.yaml                right-sized requests and limits; spec.replicas: null where KEDA takes over
  *.keda.yaml                 ScaledObjects: cron windows for known peaks, CPU for surprises (Argo CD sync wave 1)
  REPORT.md                   the why, the dollars, and the replica hand-over to run before merging
```

`kubesage/demo` was generated from a mock analysis of the demo shop, with the node-pool migration left out so
it runs on any cluster's nodes (and the base drops the demo's node pinning for the same reason). Point a
controller at it to watch the whole thing work on a cluster with KEDA:

```bash
kubectl apply -f deploy/flux/rightsizing.yaml      # Flux
kubectl apply -f deploy/argocd/rightsizing.yaml    # or Argo CD: an ApplicationSet over kubesage/*
kubectl -n demo get deploy,scaledobject,hpa
```

Even right-sized, the demo requests about 5.5 GiB of memory once KEDA holds its minimum replicas (the base,
the "before" of the story, asks for more): give the cluster that much allocatable memory, or the pods stay
Pending. In your repo, `apps/<namespace>` holds your manifests and KubeSage keeps
`kubesage/<namespace>` up to date on its own branches; `kubesage bootstrap argocd|flux --repo-url <your repo>`
wires your controller to it.
