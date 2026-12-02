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

// Pass an unwrapped GitHub API-shaped PR returned by the discovered MCP read tool.
// Never fill missing identity fields with the intended request's values.
function githubPullRequestDetails(pr) {
  if (!pr || typeof pr !== "object") throw new Error("Missing GitHub pull request metadata")
  return {
    state: pr.state, sourceProject: pr.head?.repo?.full_name, targetProject: pr.base?.repo?.full_name,
    source: pr.head?.ref, target: pr.base?.ref, url: pr.html_url, draft: pr.draft, headSha: pr.head?.sha,
    assignees: Array.isArray(pr.assignees) ? pr.assignees.map((user) => user?.login) : undefined,
  }
}

async function publish({
  project, webProject, source, target, title, list, details, create,
  provider = "gitlab", defaultAssignees = [], canAssignOnCreate = provider === "gitlab", hasAssignee,
}) {
  if (!["gitlab", "github"].includes(provider)) throw new Error("Unsupported publishing provider")
  const github = provider === "github"
  const label = github ? "pull request" : "merge request"
  const service = github ? "GitHub" : "GitLab"
  if (github && (typeof project !== "string" || !/^[A-Za-z0-9][A-Za-z0-9-]*\/[A-Za-z0-9_.-]+$/.test(project) ||
      [".", ".."].includes(project.split("/")[1]) ||
      typeof webProject !== "string" || webProject.toLowerCase() !== `https://github.com/${project.toLowerCase()}`)) {
    throw new Error("Missing verified GitHub repository identity")
  }
  const sameProject = (value) => typeof value === "string" &&
    (github ? value.toLowerCase() === project.toLowerCase() : value === project)
  const matches = (mr) => mr.state === (github ? "open" : "opened") && sameProject(mr.sourceProject) &&
    sameProject(mr.targetProject) && mr.source === source && mr.target === target
  const verifiedUrl = (mr) => {
    const prefix = `${webProject}${github ? "/pull/" : "/-/merge_requests/"}`
    if (!matches(mr) || typeof mr.url !== "string" ||
        !(github ? mr.url.toLowerCase().startsWith(prefix.toLowerCase()) : mr.url.startsWith(prefix)) ||
        !/^[1-9]\d*$/.test(mr.url.slice(prefix.length))) {
      throw new Error(`Missing verified ${label} details or URL`)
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
          seen.has(next)) throw new Error(`Cannot establish complete ${label} listing`)
      for (const item of items) {
        const mr = await details(item)
        if (!mr || !["state", "sourceProject", "targetProject", "source", "target"].every(
          (field) => typeof mr[field] === "string" && mr[field]
        )) throw new Error(`Cannot establish ${label} identity`)
        if (matches(mr)) {
          const url = verifiedUrl(mr)
          if (found && found !== url) throw new Error(`Multiple matching open ${label}s`)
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
  if (typeof create !== "function") throw new Error(`${service} MCP cannot create a ${label}`)
  const subject = typeof title === "string" && title.trim().replace(/^(?:Draft|WIP):\s*/i, "")
  if (!subject || !subject.trim() || /[\r\n]/.test(subject)) throw new Error(`Missing valid ${label} title`)
  const validDefaults = validUsernames(defaultAssignees)
  const requested = validDefaults && canAssignOnCreate
    ? [...new Set(defaultAssignees.map((name) => name.toLowerCase()))] : []
  let mr, url
  try {
    mr = await create(github ? subject : `Draft: ${subject}`, requested, { draft: true })
    url = verifiedUrl(mr)
    if (github && mr.draft !== true) throw new Error("GitHub draft status is unverified")
  } catch {
    // The write could have succeeded even if its response was lost.
    const recovered = await find()
    if (recovered) return { status: "existing", url: recovered }
    throw new Error(`${github ? "PR" : "MR"} creation unconfirmed; preserve the workflow and retry lookup first`)
  }
  const result = { status: "created", url }
  if (!validDefaults) {
    result.assignment = { status: "unconfirmed", reason: `Invalid ${github ? "github_" : ""}default_assignees configuration` }
  } else if (defaultAssignees.length && !canAssignOnCreate) {
    result.assignment = { status: "unconfirmed", reason: `${service} MCP cannot set the configured assignees on creation` }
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

// Call after publication with adapters bound to the verified project and MR IID / PR number.
async function applyDefaults({ publication, defaults = [], readUsers, updateUsers, retry = false, provider = "gitlab" }, role) {
  if (!["gitlab", "github"].includes(provider)) throw new Error("Unsupported publishing provider")
  const service = provider === "github" ? "GitHub" : "GitLab"
  const label = provider === "github" ? "PR" : "MR"
  if (!validUsernames(defaults)) return { status: "unconfirmed", reason: `Invalid ${provider === "github" ? "github_" : ""}default_${role} configuration` }
  if (!defaults.length || (publication.status !== "created" && !(publication.status === "existing" && retry))) {
    return { status: "skipped" }
  }
  if (typeof readUsers !== "function" || typeof updateUsers !== "function") {
    return { status: "unconfirmed", reason: `${service} MCP cannot read or update ${label} ${role}` }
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
    return { status: "unconfirmed", reason: `Could not read existing ${label} ${role}; no update attempted` }
  }
  if (!validUsernames(current)) {
    return { status: "unconfirmed", reason: `${service} MCP did not provide a complete ${label} ${role} list; no update attempted` }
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
      // GitHub review requests are additive: never re-request existing users or
      // replace pending requests/teams. Assignment and GitLab updates use unions.
      const users = provider === "github" && role === "reviewers"
        ? missingUsernames(expected, current) : expected
      await updateUsers(users)
    } catch {
      // The write may have succeeded. Confirm by reading, never retry blindly.
    }
    const result = await confirm()
    if (result) return result
  } catch {
    // Keep the published MR and report that the separate assignment step is incomplete.
  }
  return { status: "unconfirmed", reason: `Could not verify ${label} ${role} after update` }
}

async function assignDefaults({ readAssignees, updateAssignees, ...options }) {
  return applyDefaults({ ...options, readUsers: readAssignees, updateUsers: updateAssignees }, "assignees")
}

async function requestDefaultReviewers({ readReviewers, updateReviewers, ...options }) {
  return applyDefaults({ ...options, readUsers: readReviewers, updateUsers: updateReviewers }, "reviewers")
}
