---
name: talos-inspect
description: Read-only Talos Linux node, etcd, and system-service inspection workflow using talosctl with strict safety guardrails.
---

# Talos Linux Inspection Skill

Use this workflow when investigating Talos Linux nodes, control-plane health, kernel/service logs, or networking issues via `talosctl` (`TALOSCONFIG=/home/agent/.talos/config`).

## Guardrails

- **Strictly read-only:** Never run or suggest executing mutating commands inside the session (`apply-config`, `upgrade`, `reboot`, `shutdown`, `reset`, `bootstrap`, `edit`, `patch`, `etcd remove-member`).
- Always specify `--nodes <node-ip-or-host>` explicitly when targeting a specific node.

## Step 1: Verify Context & Cluster Health

```bash
talosctl config info
talosctl version --nodes <node>
talosctl health --wait-timeout 30s
```

## Step 2: Check Core Services & Cluster Members

```bash
talosctl services --nodes <node>
talosctl service <service-name> --nodes <node>
talosctl get members --nodes <node>
```

Focus on degraded services (`kubelet`, `etcd`, `apid`, `machined`, `cri`, `containerd`, `udevd`).

## Step 3: Inspect Logs, Kernel Messages & Resources

```bash
talosctl logs <service-name> --nodes <node> --tail 200
talosctl dmesg --nodes <node> | tail -n 100
talosctl get addresses,links,routes --nodes <node>
talosctl disks --nodes <node>
talosctl mounts --nodes <node>
```

## Step 4: Correlate & Report

- Normalize all timestamps to **UTC** and correlate with Kubernetes node conditions (`kubectl describe node <node>`) and Grafana metrics/logs when relevant.
- Summarize:
  1. Affected node(s) and service state
  2. Relevant log/dmesg evidence with timestamps
  3. Safe, operator-executed remediation steps
