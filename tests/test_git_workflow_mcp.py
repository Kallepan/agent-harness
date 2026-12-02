"""Exercise the actual Code Mode publish function with in-memory MCP adapters."""

import shutil
import subprocess
from pathlib import Path

import pytest

HELPER = Path(__file__).resolve().parents[1] / "agent/skills/git-workflow/publish.js"


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is required for Code Mode helper tests")
def test_merge_request_lookup_and_recovery():
    cases = r"""
const assert = require("node:assert/strict")
const request = {
  project: "123", webProject: "https://gitlab.example/team/repo", source: "fix/bug", target: "trunk",
  title: "Fix token expiration",
  details: async (item) => item,
}
const mr = {
  state: "opened", sourceProject: "123", targetProject: "123", source: "fix/bug", target: "trunk",
  url: `${request.webProject}/-/merge_requests/12`,
}
;(async () => {
  let writes = 0
  const unexpectedWrite = async () => { writes++; throw Error("must not write") }
  const existing = await publish({
    ...request, create: unexpectedWrite,
    list: async (cursor) => cursor === null
      ? { items: [{ ...mr, sourceProject: "fork" }, { ...mr, target: "stable" }], next: "page2" }
      : { items: [mr], next: null },
  })
  assert.deepEqual(existing, { status: "existing", url: mr.url })
  assert.equal(writes, 0)
  await assert.rejects(publish({
    ...request, create: unexpectedWrite, list: async () => ({ items: [] }),
  }), /complete/)
  await assert.rejects(publish({
    ...request, create: unexpectedWrite, list: async () => ({ items: [{}], next: null }),
  }), /identity/)
  assert.equal(writes, 0)
  await assert.rejects(publish({
    ...request, list: async () => ({ items: [], next: null }),
  }), /cannot create/)
  let visible = false
  const list = async () => ({ items: visible ? [mr] : [], next: null })
  await assert.rejects(publish({
    ...request, list, create: async () => { writes++; throw Error("MCP unavailable") },
  }), /unconfirmed/)
  assert.equal(writes, 1)
  const recovered = await publish({
    ...request, list, create: async () => { writes++; visible = true; throw Error("response lost") },
  })
  assert.deepEqual(recovered, { status: "existing", url: mr.url })
  assert.deepEqual(await publish({ ...request, list, create: unexpectedWrite }), recovered)
  assert.equal(writes, 2)
  const created = await publish({
    ...request, title: "Draft: Fix token expiration", list: async () => ({ items: [], next: null }),
    create: async (title) => { assert.equal(title, "Draft: Fix token expiration"); return mr },
  })
  assert.deepEqual(created, { status: "created", url: mr.url })
  let assignees = ["current-owner"]
  let assignments = 0
  const assign = {
    publication: created, defaults: ["alice", "Alice", "bob"],
    readAssignees: async () => assignees,
    updateAssignees: async (names) => {
      assignments++
      assignees = names
      throw Error("assignment response lost")
    },
  }
  assert.deepEqual(await assignDefaults({ ...assign, publication: existing }), { status: "skipped" })
  assert.deepEqual(await assignDefaults({ ...assign, defaults: [] }), { status: "skipped" })
  assert.equal((await assignDefaults({ ...assign, defaults: ["@alice"] })).status, "unconfirmed")
  for (const omitted of [undefined, null]) {
    assert.deepEqual(await assignDefaults({
      ...assign, publication: existing, retry: true, readAssignees: async () => omitted,
    }), {
      status: "unconfirmed", reason: "GitLab MCP did not provide a complete MR assignees list; no update attempted",
    })
  }
  assert.equal(assignments, 0)
  assert.deepEqual(await assignDefaults(assign),
    { status: "verified", assignees: ["current-owner", "alice", "bob"] })
  assert.equal(assignments, 1)
  assert.equal((await assignDefaults({ ...assign, publication: existing, retry: true })).status, "verified")
  assert.equal(assignments, 1)
  assert.equal((await assignDefaults({
    ...assign, defaults: ["missing"], updateAssignees: async () => {},
  })).status, "unconfirmed")
  let reviewers = ["existing-reviewer"]
  let reviewUpdates = 0
  const review = {
    publication: created, defaults: ["bob", "Bob"],
    readReviewers: async () => reviewers,
    updateReviewers: async (names) => { reviewUpdates++; reviewers = names },
  }
  assert.deepEqual(await requestDefaultReviewers({ ...review, defaults: [] }), { status: "skipped" })
  assert.deepEqual(await requestDefaultReviewers({ ...review, publication: existing }), { status: "skipped" })
  assert.equal((await requestDefaultReviewers({ ...review, updateReviewers: undefined })).status, "unconfirmed")
  assert.equal(reviewUpdates, 0)
  assert.deepEqual(await requestDefaultReviewers(review),
    { status: "verified", reviewers: ["existing-reviewer", "bob"] })
  assert.equal((await requestDefaultReviewers({ ...review, publication: existing, retry: true })).status, "verified")
  assert.equal(reviewUpdates, 1)
  assert.deepEqual(assignees, ["current-owner", "alice", "bob"])
})().catch((error) => { console.error(error); process.exitCode = 1 })
"""
    result = subprocess.run(
        ["node", "-"], input=HELPER.read_text() + cases, text=True, capture_output=True, check=False,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is required for Code Mode helper tests")
def test_assign_on_create_without_assignees_in_mcp_response():
    cases = r"""
const assert = require("node:assert/strict")
const mr = {
  state: "opened", sourceProject: "123", targetProject: "123", source: "fix/bug", target: "trunk",
  url: "https://gitlab.example/team/repo/-/merge_requests/12",
}
const submissions = []
const request = {
  project: "123", webProject: "https://gitlab.example/team/repo", source: mr.source, target: mr.target,
  title: "Fix bug", defaultAssignees: ["alice", "Alice", "bob"],
  list: async () => ({ items: [], next: null }), details: async (item) => item,
  create: async (title, names) => { submissions.push({ title, names }); return mr },
}
;(async () => {
  const verified = await publish({
    ...request, hasAssignee: async (url, name) => url === mr.url && ["alice", "bob"].includes(name),
  })
  assert.deepEqual(submissions, [{ title: "Draft: Fix bug", names: ["alice", "bob"] }])
  assert.deepEqual(verified, {
    status: "created", url: mr.url, assignment: { status: "verified", usernames: ["alice", "bob"] },
  })
  const unconfirmed = await publish({
    ...request, hasAssignee: async (_, name) => {
      if (name === "bob") throw Error("cannot check")
      return true
    },
  })
  assert.equal(unconfirmed.status, "created")
  assert.equal(unconfirmed.url, mr.url)
  assert.equal(unconfirmed.assignment.status, "unconfirmed")
  assert.deepEqual(unconfirmed.assignment.usernames, ["bob"])
  assert.equal(submissions.length, 2)

  const reused = await publish({ ...request, list: async () => ({ items: [mr], next: null }) })
  assert.deepEqual(reused, { status: "existing", url: mr.url })
  assert.equal(submissions.length, 2)

  const unsupported = await publish({ ...request, canAssignOnCreate: false })
  assert.equal(unsupported.status, "created")
  assert.equal(unsupported.assignment.status, "unconfirmed")
  assert.deepEqual(submissions[2].names, [])

  let visible = false
  let attempts = 0
  const recovered = await publish({
    ...request, list: async () => ({ items: visible ? [mr] : [], next: null }),
    create: async (_, names) => {
      assert.deepEqual(names, ["alice", "bob"])
      attempts++
      visible = true
      throw Error("response lost")
    },
  })
  assert.deepEqual(recovered, { status: "existing", url: mr.url })
  assert.equal(attempts, 1)
})().catch((error) => { console.error(error); process.exitCode = 1 })
"""
    result = subprocess.run(
        ["node", "-"], input=HELPER.read_text() + cases, text=True, capture_output=True, check=False,
    )
    assert result.returncode == 0, result.stderr
