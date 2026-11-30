---
name: gitlab-issue
description: End-to-end workflow for fetching a GitLab issue via MCP, creating a feature/fix branch, implementing changes in /workspace, and running tests.
---

# GitLab Issue Implementation Skill

Use this workflow when the user provides a GitLab issue URL, issue IID, or asks you to implement a tracked GitLab issue.

## Step 1: Fetch the Issue via GitLab MCP

1. Extract the GitLab project path and issue IID from the user's prompt or URL.
2. Use the configured **GitLab MCP** tools to fetch:
   - Issue title, description, labels, milestone, and acceptance criteria.
   - Existing comments/discussions and any linked Merge Requests so you do not duplicate prior work.
3. Summarize the requirements and confirm any ambiguities with the user before writing code.

## Step 2: Sync & Branch the Repository

1. Locate the repository under `/workspace/<repo-name>`. If it is missing or out of date, run:
   ```bash
   uv run /opt/harness/scripts/sync_repos.py
   ```
2. Verify the working tree is clean (`git status`) and base your work off the latest default branch (`git fetch origin`).
3. Create a dedicated branch named after the issue type and IID:
   ```bash
   git checkout -b fix/issue-<iid>-<short-slug> origin/main
   ```
   *(Use `feat/` for features, `fix/` for bugs, `chore/` for maintenance.)*

## Step 3: Implement & Test

1. Inspect the relevant modules and existing test suite before editing.
2. Implement the minimal, clean solution that satisfies the issue's acceptance criteria.
3. Add or update unit/integration tests covering the new behavior and edge cases.
4. Run the repository's test suite and linters; fix any failures before proceeding.

## Step 4: Review & Handoff

1. Run `git status` and `git diff --stat` to verify only intended files changed and no secrets or temporary files were added.
2. Present a concise summary of:
   - What changed and why
   - Exact test/linter commands run and their results
   - Proposed commit message and MR description referencing `Closes #<iid>`
3. **Ask the user for confirmation** before committing, pushing the branch, or opening a GitLab Merge Request.
