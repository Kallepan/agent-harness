---
name: k8s-triage
description: Read-only Kubernetes and Grafana (Prometheus + Loki) incident triage workflow correlating cluster events, metrics, and logs in UTC.
---

# Kubernetes & Observability Triage Skill

Use this workflow when triaging failing pods, CrashLoopBackOffs, elevated error rates, latency spikes, or alerts in Kubernetes.

## Guardrails

- **Strictly read-only:** Use the read-only `kubernetes` MCP server, `grafana` MCP server (PromQL / LogQL), and read-only `kubectl` commands (`get`, `describe`, `logs`, `top`, `events`).
- Never mutate cluster resources (`apply`, `delete`, `patch`, `edit`, `scale`, `rollout restart`).

## Step 1: Scope & Live Workload State

Identify namespace, workload, and incident time window (in **UTC**):

```bash
kubectl get pods,deploy,rs,hpa -n <namespace> -o wide
kubectl get events -n <namespace> --sort-by=.lastTimestamp | tail -n 30
kubectl describe pod <pod-name> -n <namespace>
```

Check restart counts, exit codes (`137` OOMKilled, `1` app error, `143` SIGTERM), probe failures, and image pull or scheduling errors.

## Step 2: Inspect Container Logs

```bash
kubectl logs <pod-name> -n <namespace> --tail=200
kubectl logs <pod-name> -n <namespace> --previous --tail=200
```

## Step 3: Correlate via Grafana MCP (Prometheus + Loki)

- **Prometheus (PromQL):** Query golden signals around the incident window (request error rate, p95/p99 latency, CPU throttling, memory working set vs limits).
- **Loki (LogQL):** Filter by `{namespace="<namespace>", app="<app>"}` around the exact spike/restart timestamp to capture errors across replicas.

## Step 4: Deliver Structured Root-Cause Report

1. **UTC Timeline:** Ordered sequence aligning K8s events, metric anomalies, and log errors.
2. **Root Cause Hypothesis:** Ranked by confidence with exact evidence (pod names, timestamps, PromQL/LogQL outputs).
3. **Recommended Remediation:** Concrete, safe actions for the human operator to review and apply.
