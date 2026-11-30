---
name: tofu-plan
description: Safe OpenTofu/Terraform code review and change-planning workflow for infrastructure repositories in /workspace without applying live changes.
---

# OpenTofu / Infrastructure Review Skill

Use this workflow when reviewing or preparing infrastructure-as-code changes (e.g., under `/workspace/catalog/tofu` or `/workspace/homelab-administration`).

## Guardrails

- **Never run `tofu apply`, `tofu destroy`, `terraform apply`, or `terraform destroy`.**
- Never print or commit state files (`*.tfstate*`), `.tfvars` containing secrets, or provider credentials.

## Step 1: Inspect Repository & Branch State

1. Verify `git status` and ensure work is on a dedicated branch (`feat/...`, `fix/...`, `chore/...`).
2. Review module layout, variable definitions, provider versions, and backend configuration.

## Step 2: Validate Configuration & Diff

1. Check formatting and static validation where tooling is available (`tofu fmt -check`, `tofu validate`).
2. Review every proposed resource change for:
   - Unintended replacements (`forces replacement` / destroy-and-recreate on stateful resources like PVCs, databases, or Talos nodes)
   - Least-privilege RBAC / network policies / firewall rules
   - Secret handling (references to secret stores/env vars rather than plaintext)
   - Naming consistency and tagging/labeling conventions

## Step 3: Handoff

Summarize:
- Modules and resources affected
- Any destructive or replacement risks highlighted clearly
- Exact verification/plan commands for the human operator to run in CI or locally before applying
