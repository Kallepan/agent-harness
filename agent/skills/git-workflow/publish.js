// Paste into Code Mode; adapters normalize the live MCP tool schemas.
function validUsernames(names) {
  return Array.isArray(names) && names.every(
    (name) => typeof name === "string" && /^[A-Za-z0-9_.-]+$/.test(name)
  )
}

function missingUsernames(expected, actual) {
  const present = new Set((validUsernames(actual) ? actual : []).map((name) => name.toLowerCase()))
  return expected.filter((name) => !present.has(name.toLowerCase()))
}

async function publish({
  project, webProject, source, target, title, list, details, create,
  defaultAssignees = [], canAssignOnCreate = true, hasAssignee,
}) {
  const matches = (mr) => mr.state === "opened" && mr.sourceProject === project &&
    mr.targetProject === project && mr.source === source && mr.target === target
  const verifiedUrl = (mr) => {
    const prefix = `${webProject}/-/merge_requests/`
    if (!matches(mr) || typeof mr.url !== "string" || !mr.url.startsWith(prefix) ||
        !/^[1-9]\d*$/.test(mr.url.slice(prefix.length))) {
      throw new Error("Missing verified merge request details or URL")
    }
    return mr.url
  }
  async function find() {
    let cursor = null
    const seen = new Set()
    let found = null
    do {
      const { items, next } = await list(cursor)
      if (!Array.isArray(items) || !(next === null || (typeof next === "string" && next)) ||
          seen.has(next)) throw new Error("Cannot establish complete merge request listing")
      for (const item of items) {
        const mr = await details(item)
        if (!mr || !["state", "sourceProject", "targetProject", "source", "target"].every(
          (field) => typeof mr[field] === "string" && mr[field]
        )) throw new Error("Cannot establish merge request identity")
        if (matches(mr)) {
          const url = verifiedUrl(mr)
          if (found && found !== url) throw new Error("Multiple matching open merge requests")
          found = url
        }
      }
      seen.add(next)
      cursor = next
    } while (cursor !== null)
    return found
  }
  const existing = await find()
  if (existing) return { status: "existing", url: existing }
  if (typeof create !== "function") throw new Error("GitLab MCP cannot create a merge request")
  const subject = typeof title === "string" && title.trim().replace(/^(?:Draft|WIP):\s*/i, "")
  if (!subject || /[\r\n]/.test(subject)) throw new Error("Missing valid merge request title")
  const validDefaults = validUsernames(defaultAssignees)
  const requested = validDefaults && canAssignOnCreate
    ? [...new Set(defaultAssignees.map((name) => name.toLowerCase()))] : []
  let mr, url
  try {
    mr = await create(`Draft: ${subject}`, requested)
    url = verifiedUrl(mr)
  } catch {
    // The write could have succeeded even if its response was lost.
    const recovered = await find()
    if (recovered) return { status: "existing", url: recovered }
    throw new Error("MR creation unconfirmed; preserve the workflow and retry lookup first")
  }
  const result = { status: "created", url }
  if (!validDefaults) {
    result.assignment = { status: "unconfirmed", reason: "Invalid default_assignees configuration" }
  } else if (defaultAssignees.length && !canAssignOnCreate) {
    result.assignment = { status: "unconfirmed", reason: "GitLab MCP cannot set the configured assignees on creation" }
  } else if (requested.length) {
    // The creation adapter must either submit these names or fail; never silently drop them.
    // Verify after establishing creation so read failures cannot enter write recovery.
    let missing = missingUsernames(requested, mr.assignees)
    if (missing.length && typeof hasAssignee === "function") {
      const verified = await Promise.allSettled(missing.map(async (name) => hasAssignee(url, name)))
      missing = missing.filter((_, i) => verified[i].status !== "fulfilled" || verified[i].value !== true)
    }
    result.assignment = missing.length
      ? { status: "unconfirmed", reason: "Assignees submitted on creation but not verified", usernames: missing }
      : { status: "verified", usernames: requested }
  }
  return result
}

// Call after publication with adapters bound to the verified project and MR IID.
async function applyDefaults({ publication, defaults = [], readUsers, updateUsers, retry = false }, role) {
  if (!validUsernames(defaults)) return { status: "unconfirmed", reason: `Invalid default_${role} configuration` }
  if (!defaults.length || (publication.status !== "created" && !(publication.status === "existing" && retry))) {
    return { status: "skipped" }
  }
  if (typeof readUsers !== "function" || typeof updateUsers !== "function") {
    return { status: "unconfirmed", reason: `GitLab MCP cannot read or update MR ${role}` }
  }
  let expected
  const confirm = async () => {
    const actual = await readUsers()
    return validUsernames(actual) && !missingUsernames(expected, actual).length
      ? { status: "verified", [role]: actual } : null
  }
  let current
  try {
    current = await readUsers()
  } catch {
    return { status: "unconfirmed", reason: `Could not read existing MR ${role}; no update attempted` }
  }
  if (!validUsernames(current)) {
    return { status: "unconfirmed", reason: `GitLab MCP did not provide a complete MR ${role} list; no update attempted` }
  }
  try {
    const union = new Map()
    for (const name of [...current, ...defaults]) {
      if (!union.has(name.toLowerCase())) union.set(name.toLowerCase(), name)
    }
    expected = [...union.values()]
    if (expected.length === new Set(current.map((name) => name.toLowerCase())).size) {
      return { status: "verified", [role]: current }
    }
    try {
      await updateUsers(expected)
    } catch {
      // The write may have succeeded. Confirm by reading, never retry blindly.
    }
    const result = await confirm()
    if (result) return result
  } catch {
    // Keep the published MR and report that the separate assignment step is incomplete.
  }
  return { status: "unconfirmed", reason: `Could not verify MR ${role} after update` }
}

async function assignDefaults({ readAssignees, updateAssignees, ...options }) {
  return applyDefaults({ ...options, readUsers: readAssignees, updateUsers: updateAssignees }, "assignees")
}

async function requestDefaultReviewers({ readReviewers, updateReviewers, ...options }) {
  return applyDefaults({ ...options, readUsers: readReviewers, updateUsers: updateReviewers }, "reviewers")
}
