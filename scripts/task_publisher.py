"""Import and publish a reviewed task bundle without opening the task checkout."""

import base64
import http.client
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import quote, urlencode

from git_change.git import BRANCH, REF, SHA, WorkflowError, protection, require
from git_change.records import save
from git_change.validation import safe_path


ROOT = Path("/workspace")
STATE = ROOT / "task.json"
BARE = ROOT / "repository.git"
MAX_BUNDLE = 32 * 1024 * 1024
DIFF_LIMIT = 64_000


def git(*args, state=None, ok=(0,)):
    env = {
        "PATH": os.environ["PATH"], "HOME": "/home/agent",
        "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_TERMINAL_PROMPT": "0", "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_SSL_CAINFO": "/etc/ssl/certs/ca-certificates.crt",
    }
    if state:
        token = os.environ.get("TASK_PUBLISH_TOKEN", "")
        username = "x-access-token" if state["provider"] == "github" else "oauth2"
        header = base64.b64encode(f"{username}:{token}".encode()).decode()
        env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0=f"http.{state['url']}.extraHeader",
                   GIT_CONFIG_VALUE_0=f"Authorization: Basic {header}")
    result = subprocess.run(
        ["git", "-c", "http.followRedirects=false", "-c", "core.hooksPath=/dev/null", *args],
        cwd=ROOT, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=180, check=False,
    )
    require(result.returncode in ok, f"Publisher git {args[0]} failed (exit {result.returncode})")
    return result.stdout.decode(errors="surrogateescape").removesuffix("\n")


def bare(*args, **kwargs):
    return git("--git-dir=" + str(BARE), *args, **kwargs)


def refs(state, *patterns):
    output = git("ls-remote", "--symref", "--", state["url"], *patterns, state=state)
    refs_by_name = {}
    for line in output.splitlines():
        value, name = line.split("\t", 1)
        if name != "HEAD" or value.startswith("ref: "):
            refs_by_name[name] = value
    return refs_by_name


def target_branch(remote):
    target = remote.get("HEAD", "").removeprefix("ref: ")
    require(target.startswith(REF) and SHA.fullmatch(remote.get(target, "")),
            "Cannot resolve the repository's default branch")
    return target.removeprefix(REF)


def prepare(request):
    provider, host, project, branch = (request[key] for key in ("provider", "host", "project", "branch"))
    require(provider in {"github", "gitlab"} and (host == "github.com" if provider == "github" else True),
            "Unsupported publisher provider")
    require(re.fullmatch(r"[a-zA-Z0-9.-]+(?::[0-9]+)?", host) and
            re.fullmatch(r"[\w.-]+(?:/[\w.-]+)+", project, re.ASCII) and
            not {".", ".."}.intersection(project.split("/")), "Invalid publisher repository")
    require(len(branch) <= 80 and BRANCH.fullmatch(branch), "Expected a new feat/, fix/, or chore/ branch")
    require(os.environ.get("TASK_PUBLISH_TOKEN"), "Configure a publishing credential for this provider")
    require(not STATE.exists(), "Task already prepared")
    state = {
        "provider": provider, "host": host, "project": project, "branch": branch,
        "url": f"https://{host}/{project}.git", "defaults": request["defaults"],
    }
    remote = refs(state, "HEAD", REF + "*")
    base = target_branch(remote)
    protection(branch, base, base)
    require(REF + branch not in remote, "Task branch already exists")
    state.update(base_branch=base, base=remote[REF + base])
    git("init", "--bare", "--template=", str(BARE))
    bare("fetch", "--no-tags", "--", state["url"], f"{REF + base}:refs/heads/seed", state=state)
    require(bare("rev-parse", "refs/heads/seed") == state["base"], "Target moved during setup; start again")
    with tempfile.TemporaryDirectory() as directory:
        bundle = Path(directory) / "seed.bundle"
        bare("bundle", "create", str(bundle), "refs/heads/seed")
        require(bundle.stat().st_size <= MAX_BUNDLE, "Seed bundle exceeds the pilot size limit")
        save(STATE, state)
        return {"base": state["base"], "base_branch": base, "seed": base64.b64encode(bundle.read_bytes()).decode()}


def review(state, request):
    require("publishing_sha" not in state, "Publication already started; resume the accepted candidate")
    head = request["sha"]
    require(SHA.fullmatch(head), "Invalid candidate commit")
    with tempfile.NamedTemporaryFile() as bundle:
        content = base64.b64decode(request["bundle"], validate=True)
        require(len(content) <= MAX_BUNDLE, "Candidate bundle exceeds the pilot size limit")
        bundle.write(content)
        bundle.flush()
        require(bare("bundle", "list-heads", bundle.name).splitlines() == [f"{head} HEAD"],
                "Bundle must contain exactly the named candidate")
        bare("bundle", "verify", bundle.name)
        bare("-c", "fetch.fsckObjects=true", "fetch", "--no-tags", "--", bundle.name, "HEAD")
    require(bare("rev-parse", "FETCH_HEAD") == head and
            bare("rev-list", "--parents", "-n1", head).split() == [head, state["base"]],
            "Candidate must be a single commit on top of the recorded starting commit")
    subject = bare("show", "-s", "--format=%s", head)
    prefix = state["branch"].split("/", 1)[0]
    require(re.fullmatch(rf"{prefix}(?:\([a-z0-9][a-z0-9./_-]*\))?!?: \S[^\r\n]*", subject),
            "Commit subject must follow the task branch's Conventional Commit type")
    paths = bare("diff", "--name-only", "--no-renames", "-z", state["base"], head).split("\0")[:-1]
    require(paths, "Candidate has no changes")
    for path in paths:
        safe_path(path)
    bare("diff", "--check", state["base"], head)
    require(not bare("grep", "-I", "-l", "-E", "-e", "-----BEGIN ([A-Z0-9]+ )*PRIVATE KEY-----",
                     head, "--", *(f":(literal){path}" for path in paths), ok=(0, 1)),
            "Potential private key in candidate files")
    diff = bare("diff", "--no-ext-diff", "--no-textconv", "--no-renames", state["base"], head)
    require(len(json.dumps(diff)) <= DIFF_LIMIT, "Candidate diff exceeds the pilot review limit")
    bare("update-ref", "refs/heads/candidate", head)
    state["candidate"] = head
    save(STATE, state)
    return {"sha": head, "diff": diff, "paths": paths}


def api(state, method, path, body=None):
    github = state["provider"] == "github"
    conn = http.client.HTTPSConnection("api.github.com" if github else state["host"], timeout=45)
    headers = {"User-Agent": "opencode-agent-harness", "Accept": "application/json"}
    token = os.environ["TASK_PUBLISH_TOKEN"]
    headers.update({"Authorization": "Bearer " + token} if github else {"PRIVATE-TOKEN": token})
    if body is not None:
        headers["Content-Type"] = "application/json"
    try:
        conn.request(method, path, json.dumps(body) if body is not None else None, headers)
        response = conn.getresponse()
        require(200 <= response.status < 300, f"Draft provider {method} failed (HTTP {response.status})")
        content = response.read(8 * 1024 * 1024 + 1)
        require(len(content) <= 8 * 1024 * 1024, "Draft provider response was too large")
        return json.loads(content)
    finally:
        conn.close()


def find_draft(state, path):
    github = state["provider"] == "github"
    branch, base, project = state["branch"], state["base_branch"], state["project"]
    query = {"state": "open", "head": project.split("/")[0] + ":" + branch, "base": base} if github else {
        "state": "opened", "source_branch": branch, "target_branch": base,
    }
    matches = []
    for page in range(1, 21):
        batch = api(state, "GET", path + "?" + urlencode({**query, "page": page, "per_page": 100}))
        require(isinstance(batch, list), "Unexpected draft lookup response")
        for item in batch:
            if github:
                same_project = all(
                    (item.get(side, {}).get("repo") or {}).get("full_name", "").lower() == project.lower()
                    for side in ("head", "base")
                )
                if same_project and item["head"]["ref"] == branch and item["base"]["ref"] == base:
                    matches.append(item)
            elif (item.get("source_project_id") == item.get("target_project_id") == state["project_id"]
                  and item.get("source_branch") == branch and item.get("target_branch") == base):
                matches.append(item)
        if len(batch) < 100:
            break
    else:
        raise WorkflowError("Draft lookup exceeded the pilot pagination limit")
    require(len(matches) <= 1, "Multiple matching open requests; refusing to publish")
    return matches[0] if matches else None


def apply_defaults(state, path, item):
    defaults = state["defaults"]
    if state["provider"] == "github":
        number = item["number"]
        assignees = defaults["assignees"]
        reviewers = defaults["reviewers"]
        if assignees:
            issue = api(state, "POST", path + f"/issues/{number}/assignees", {"assignees": assignees})
            require(set(map(str.lower, assignees)) <= {user["login"].lower() for user in issue["assignees"]},
                    "GitHub did not apply all default assignees")
        if reviewers:
            pull = api(state, "POST", path + f"/pulls/{number}/requested_reviewers", {"reviewers": reviewers})
            require(set(map(str.lower, reviewers)) <= {user["login"].lower() for user in pull["requested_reviewers"]},
                    "GitHub did not apply all default reviewers")
        return
    fields = {}
    for role, field in (("assignees", "assignee_ids"), ("reviewers", "reviewer_ids")):
        if not defaults[role]:
            continue
        current = item.get(role)
        require(isinstance(current, list), f"Cannot verify current GitLab {role}")
        users = {user["id"] for user in current}
        for username in defaults[role]:
            found = api(state, "GET", "/api/v4/users?" + urlencode({"username": username}))
            matches = [user["id"] for user in found if user["username"].lower() == username.lower()]
            require(len(matches) == 1, f"Could not resolve a configured GitLab {role} username")
            users.add(matches[0])
        fields[field] = sorted(users)
    if fields:
        updated = api(state, "PUT", path + f"/merge_requests/{item['iid']}", fields)
        for role, field in (("assignees", "assignee_ids"), ("reviewers", "reviewer_ids")):
            if field in fields:
                require(set(fields[field]) <= {user["id"] for user in updated[role]},
                        f"GitLab did not apply all default {role}")


def publish(state, request):
    sha, branch, base = request["sha"], state["branch"], state["base_branch"]
    require(sha == state.get("candidate") and SHA.fullmatch(sha), "Candidate SHA was not accepted")
    github = state["provider"] == "github"
    project = state["project"]
    project_path = (f"/repos/{project}" if github else f"/api/v4/projects/{quote(project, safe='')}")
    project_info = api(state, "GET", project_path)
    identity = project_info.get("full_name" if github else "path_with_namespace", "")
    require(identity.lower() == project.lower(), "Draft provider resolved a different repository")
    if not github:
        state["project_id"] = project_info["id"]
    ref = REF + branch
    remote = refs(state, "HEAD", REF + "*")
    protection(branch, target_branch(remote), base)
    require(REF + base in remote, "Target branch no longer exists")
    require(remote.get(ref) in (None, sha), "Remote task branch already exists at a different commit")
    require(not state.get("pushed_sha") or remote.get(ref) == sha, "Published task branch was removed")
    if "publishing_sha" not in state:
        require(ref not in remote, "Remote task branch already exists")
        state["publishing_sha"] = sha
        state["title"], state["body"] = request["title"], request["body"]
        save(STATE, state)
    if ref not in remote:
        # Empty lease permits creation only, including when a racing writer
        # creates an ancestor ref that an ordinary non-force push could advance.
        bare("push", "--no-force", f"--force-with-lease={ref}:", "--", state["url"],
             f"{sha}:{ref}", state=state)
    require(refs(state, ref).get(ref) == sha, "Could not verify the remote candidate")
    state["pushed_sha"] = sha
    save(STATE, state)
    path = project_path + ("/pulls" if github else "/merge_requests")
    item = find_draft(state, path)
    if item is None:
        title, body = state["title"], state["body"]
        if github:
            item = api(state, "POST", path, {"title": title, "head": branch, "base": base,
                                            "body": body, "draft": True})
        else:
            body = "\n".join(line for line in body.splitlines() if not line.lstrip().startswith("/"))
            item = api(state, "POST", path, {"title": "Draft: " + title, "source_branch": branch,
                                            "target_branch": base, "description": body})
        state["created_request"] = item["number" if github else "iid"]
        save(STATE, state)
    head = item.get("head", {}).get("sha") if github else item.get("sha")
    require(head == sha, "Open request does not match the candidate commit")
    draft = item.get("draft") if github else item.get("draft", item["title"].startswith("Draft:"))
    require(draft, "Matching open request is no longer a draft")
    url = item.get("html_url" if github else "web_url", "")
    require(url.startswith(f"https://{state['host']}/"), "Unexpected draft URL")
    warning = None
    if state.get("created_request") == item["number" if github else "iid"] and not state.get("defaults_applied"):
        try:
            apply_defaults(state, project_path, item)
            state["defaults_applied"] = True
        except (WorkflowError, OSError, ValueError, http.client.HTTPException) as error:
            warning = str(error) if isinstance(error, WorkflowError) else "Could not verify draft defaults"
    state["published"] = url
    save(STATE, state)
    return {"sha": sha, "url": url, "warning": warning}


if __name__ == "__main__":
    try:
        request = json.load(sys.stdin)
        operation = sys.argv[1]
        if operation == "prepare":
            result = prepare(request)
        else:
            result = {"review": review, "publish": publish}[operation](json.loads(STATE.read_text()), request)
    except (WorkflowError, OSError, ValueError, KeyError, subprocess.SubprocessError, http.client.HTTPException) as error:
        result = {"error": str(error) if isinstance(error, WorkflowError) else
                  f"Publisher could not complete ({type(error).__name__})"}
    print(json.dumps(result, ensure_ascii=True))
