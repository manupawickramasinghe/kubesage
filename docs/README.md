# KubeSage documentation

KubeSage shows where a Kubernetes cluster's money goes, finds what is wasted and fixes it:
- cost by namespace, workload and team, with idle capacity, budgets and waste findings;
- right-sized requests;
- autoscaling for known peaks and for surprises;
- a cheaper machine pool.

It spends as little as possible on its own LLM calls, and shows every cent.

![The Control Center](../demo/screenshots/ui-before.png)

| document | read it for |
|---|---|
| [getting-started.md](getting-started.md) | **Running it yourself:** no-key demo, your API key (any OpenAI-compatible provider), or your own cluster — in that order |
| [gitops.md](gitops.md) | **In the cluster with Argo CD or Flux:** installing KubeSage (Helm chart), the overlays and pull requests it makes, the replica hand-over, and the live verification |
| [in-cluster.md](in-cluster.md) | What runs where when KubeSage runs in the cluster, read-only, and the chart's settings |
| [ui-guide.md](ui-guide.md) | **Start here.** What every part of the Control Center means, and the 3-step demo |
| [agents.md](agents.md) | The agent team (sub-agents → Thinker → Executor), the live test cases, alerts, the RAM ring and tmux view, PRs |
| [cluster.md](cluster.md) | The real cluster: 8600G desktop + 3500U laptop, networking, setup, what was installed |
| [architecture.md](architecture.md) | Components, data flow, design decisions, code map |
| [pipeline.md](pipeline.md) | Stage 1 stats and signals, triage and routing, guardrails, manifests, cost model |
| [costs.md](costs.md) | Cost allocation: how a pod is billed, idle and shared costs, teams, budgets, findings, `/metrics`, and the limits |
| [calendar.md](calendar.md) | The business calendar (working hours, Black Friday, Christmas, sales), forecasting, pre-warm and quantified savings |
| [operations.md](operations.md) | Runbook: start, after a reboot, demo-day checklist, fixes |
| [cleanup.md](cleanup.md) | Tearing it all down: what `scripts/cleanup.sh` removes on each machine, and how to check |
| [api.md](api.md) | The web server's HTTP API and `report.json` |
| [configuration.md](configuration.md) | Config directories, model and price profiles (AWS, GCP, Azure), environment variables, metrics authentication, secrets |
| [testing.md](testing.md) | The test suite and the manual checks, with the last verified results |
| [ui-review.md](ui-review.md) | UI/UX changes, advanced controls and the live verification results |
| [REVIEW_REPORT.md](REVIEW_REPORT.md) | **Updated 29 October:** merged-main and pending-stack review, 124/141 tests, 22/37 browser scenarios, live evidence and remaining findings |
| [HANDOVER.md](HANDOVER.md) | **Start here if you are taking over (1 November):** rules, state, running and presenting it, open items |

Screenshots, all taken from the live cluster (they live in [demo/screenshots](../demo/screenshots), next to the
[demo video](../demo/README.md)):

| | |
|---|---|
| ![before](../demo/screenshots/ui-before.png) **Before**: everything on the desktop, tall glass, small cores | ![after](../demo/screenshots/ui-after-apply.png) **After Apply**: everything on the laptop, right-sized |
| ![dark](../demo/screenshots/ui-after-apply-dark.png) **Dark mode** | ![phone](../demo/screenshots/ui-phone.png) **Phone (390 px)** |
