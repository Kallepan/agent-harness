"""Host-side task runner supervised by `just agent`."""

import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

from git_change.git import BRANCH, SHA
from git_change.records import save
from sync_repos import load_config, resolve_entries
from task_control import MAX_REQUEST, TOOLS, send


ROOT = Path(__file__).resolve().parent.parent
COMPOSE = ["docker", "compose", "-f", "docker-compose.yml"]
IMAGE = "opencode-agent-harness:latest"
TASK_ROOT = Path.home() / ".agent-sandbox/tasks"
PUBLISH_CREDENTIALS = Path.home() / ".agent-sandbox/publisher"
GATEWAY_MOUNT = "/home/agent/.local/state/opencode"
SCRIPT_MOUNT = f"type=bind,src={ROOT / 'scripts'},dst=/home/agent/scripts,readonly"
SAFE_FLAGS = ["--pull", "never", "--init", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges:true", "--log-driver", "none",
            "--mount", SCRIPT_MOUNT, "--entrypoint", "devbox"]
IDENTITY = ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")


class TaskError(Exception):
    pass


def docker(args, **kwargs):
    return subprocess.run(["docker", *args], cwd=ROOT, check=False, **kwargs)


def tool_args(name, args):
    if name not in TOOLS or not isinstance(args, dict) or set(args) != set(TOOLS[name][2]):
        raise TaskError("Unexpected task arguments")
    for key, value in args.items():
        if key == "checks":
            if not isinstance(value, list) or not 1 <= len(value) <= 8 or any(
                not isinstance(command, list) or not 1 <= len(command) <= 64
                or any(not isinstance(arg, str) or "\0" in arg or len(arg) > 1024 for arg in command)
                or not command[0] for command in value
            ):
                raise TaskError("Checks must be nonempty argv arrays")
        elif not isinstance(value, str) or "\0" in value or len(value) > 16000 or (key != "body" and not value.strip()):
            raise TaskError(f"Invalid task {key}")
    if "id" in args and not re.fullmatch(r"[a-f0-9]{32}", args["id"]):
        raise TaskError("Invalid task ID")
    if "sha" in args and not SHA.fullmatch(args["sha"]):
        raise TaskError("Invalid candidate SHA")
    if "title" in args and (len(args["title"]) > 180 or "\n" in args["title"] or "\r" in args["title"]):
        raise TaskError("Draft title must be a single line of at most 180 characters")
    return args


class Runner:
    def __init__(self, env):
        self.env = env
        self.model = env["HARNESS_TASK_MODEL"]
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,80}", self.model) or not env.get("OPENAI_API_KEY"):
            raise TaskError("Set HARNESS_TASK_MODEL to an OpenAI API model ID and configure OPENAI_API_KEY")
        self.host, entries, excludes, _ = load_config(ROOT / "repos.yaml")
        self.repos = {f"{entry.provider}:{entry.path}": entry for entry in resolve_entries(entries, excludes)}
        manifest = yaml.safe_load((ROOT / "repos.yaml").read_text())
        self.defaults = {
            provider: {role: manifest.get(prefix + "default_" + role) or [] for role in ("assignees", "reviewers")}
            for provider, prefix in (("gitlab", ""), ("github", "github_"))
        }
        if any(not isinstance(names, list) or any(
            not isinstance(name, str) or not re.fullmatch(r"[\w.-]+", name, re.ASCII) for name in names
        ) for settings in self.defaults.values() for names in settings.values()):
            raise TaskError("Invalid default assignees or reviewers in repos.yaml")
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.condition = threading.Condition()
        self.active = None
        self.cancelled = False
        self.session = uuid.uuid4().hex[:12]
        self.gateway = f"harness-model-{self.session}"

    def repository(self, query):
        matches = [entry for key, entry in self.repos.items()
                   if query == key or query in {entry.path, entry.rel_target}]
        if len(matches) != 1:
            raise TaskError("Use an unambiguous repository path from repos.yaml (optionally provider:path)")
        return matches[0]

    def task_path(self, task_id):
        return TASK_ROOT / task_id / "state.json"

    def container(self, task_id, flags, script, operation, payload, env, timeout):
        name = f"harness-job-{task_id}"
        cmd = [*SAFE_FLAGS, "--rm", "-i", "--name", name, *flags,
               *(arg for key in env for arg in ("--env", key)), IMAGE,
               "run", "--config", "/home/agent", "--", "python3", f"/home/agent/scripts/{script}", operation]
        with self.condition:
            if self.cancelled:
                raise TaskError("Task cancelled")
            created = docker(["create", *cmd], env={**os.environ, **env}, timeout=30,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if created.returncode:
                raise TaskError(f"Could not create the {operation} container")
            process = subprocess.Popen(
                ["docker", "start", "-ai", name], cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
        try:
            output, _ = process.communicate(json.dumps(payload).encode(), timeout=timeout)
            if process.returncode:
                raise TaskError(f"{operation.capitalize()} container exited with code {process.returncode}")
            result = json.loads(output)
            if "error" in result:
                raise TaskError(result["error"], result.get("summary"))
            return result
        except subprocess.TimeoutExpired as error:
            self.stop_container(name)
            process.kill()
            process.communicate()
            raise TaskError(f"{operation.capitalize()} timed out") from error
        except (ValueError, TypeError) as error:
            raise TaskError(f"{operation.capitalize()} container returned an invalid result") from error

    def publisher(self, state, operation, request):
        flags = ["--network", "bridge", "--mount",
                 f"type=volume,src=harness-publisher-{state['id']},dst=/workspace"]
        # Inspect untrusted bundles with no network or credential. Only the
        # publisher-owned bare repository carries over to the credentialed push.
        env = {}
        if operation == "review":
            flags[1] = "none"
        else:
            path = PUBLISH_CREDENTIALS / f"{state['provider']}-token"
            token = path.read_text().strip() if path.is_file() else ""
            if not token or not token.isprintable():
                raise TaskError(f"Configure a publishing token in {path}")
            env["TASK_PUBLISH_TOKEN"] = token
        return self.container(state["id"], flags, "task_publisher.py", operation, request, env, 600)

    def worker(self, state, operation, request):
        flags = ["--network", "none", "--memory", "4g", "--cpus", "2", "--pids-limit", "256"]
        env = {}
        if operation == "implement":
            flags += [
                "--mount", f"type=volume,src=harness-worker-{state['id']},dst=/workspace",
                "--mount", f"type=volume,src={self.gateway},dst={GATEWAY_MOUNT},readonly",
            ]
            env = {key: self.env[key] for key in IDENTITY if self.env.get(key)}
            for key, default in zip(IDENTITY, ("OpenCode Task", "opencode@localhost") * 2):
                env.setdefault(key, default)
        return self.container(state["id"], flags, "task_worker.py", operation, request, env, 1800)

    def run_job(self, state, operation, args):
        task_id = state["id"]
        folder = self.task_path(task_id).parent
        old_phase = state["phase"]
        update = {}
        error = None
        try:
            if operation in {"start", "revise"}:
                request = {"branch": state["branch"], "brief": args["brief"], "model": self.model}
                if not state.get("base"):
                    repo = self.repos[f"{state['provider']}:{state['repo']}"]
                    prepared = self.publisher(state, "prepare", {
                        "provider": repo.provider, "project": repo.path, "branch": state["branch"],
                        "host": "github.com" if repo.provider == "github" else self.host,
                        "defaults": self.defaults[repo.provider],
                    })
                    (folder / "seed").write_text(prepared.pop("seed"))
                    state.update(prepared)
                    with self.condition:
                        save(self.task_path(task_id), state)
                request.update(base=state["base"], seed=(folder / "seed").read_text())
                result = self.worker(state, "implement", request)
                update["summary"] = result["summary"]
                inspected = self.publisher(state, "review", {"sha": result["sha"], "bundle": result["bundle"]})
                (folder / "bundle.tmp").write_text(result["bundle"])
                (folder / "bundle.tmp").replace(folder / "bundle")
                update.update(inspected, phase="candidate", validated_sha=None, checks=None)
            elif operation == "validate":
                result = self.worker(state, "validate", {
                    "branch": state["branch"], "base": state["base"], "sha": state["sha"],
                    "seed": (folder / "seed").read_text(), "bundle": (folder / "bundle").read_text(),
                    "checks": args["checks"],
                })
                update.update(phase="candidate", checks=result["checks"],
                              validated_sha=state["sha"] if result["ok"] else None)
            else:
                update.update(self.publisher(state, "publish", args), phase="published")
        except (TaskError, OSError, KeyError, subprocess.SubprocessError) as failure:
            error = str(failure.args[0]) if isinstance(failure, TaskError) else f"Task runner failed ({type(failure).__name__})"
            if isinstance(failure, TaskError) and len(failure.args) > 1:
                update["summary"] = failure.args[1]
            if operation == "validate":
                update.update(validated_sha=None, checks=None)
            update["phase"] = old_phase if operation in {"validate", "publish"} else "failed"
        finally:
            with self.condition:
                if self.cancelled:
                    update.update(phase=old_phase if operation in {"validate", "publish"} else "failed")
                    error = "Task cancelled"
                    if operation == "validate":
                        update.update(validated_sha=None, checks=None)
                state.update(update, last_error=error, busy=False)
                try:
                    save(self.task_path(task_id), state)
                finally:
                    self.active = None
                    self.condition.notify_all()

    def call(self, request):
        name = request["method"]
        args = tool_args(name, request["args"])
        with self.condition:
            if name == "start":
                if self.active:
                    raise TaskError("One task can run at a time; check the current task first")
                repo, branch = self.repository(args["repo"]), args["branch"]
                if len(branch) > 80 or not BRANCH.fullmatch(branch):
                    raise TaskError("Use a new feat/, fix/, or chore/ branch")
                state = {"id": uuid.uuid4().hex, "provider": repo.provider, "repo": repo.path,
                         "branch": branch, "phase": "new"}
                self.task_path(state["id"]).parent.mkdir(parents=True, mode=0o700)
            else:
                path = self.task_path(args["id"])
                if not path.is_file():
                    raise TaskError("Unknown task ID")
                state = json.loads(path.read_text())
                if state["busy"] and self.active != state["id"]:
                    if state["operation"] in {"start", "revise"}:
                        state["phase"] = "failed"
                    state.update(busy=False, last_error="Previous runner exited before the task completed")
                    save(path, state)
                if name == "status":
                    if self.active == state["id"]:
                        self.condition.wait_for(lambda: self.active != state["id"], timeout=15)
                        state = json.loads(path.read_text())
                    return state
                if name == "cancel":
                    if self.active != state["id"]:
                        raise TaskError("Task is not running")
                    if state.get("operation") == "publish":
                        raise TaskError("Publication may already be in progress; check the task status")
                    self.cancelled = True
                    self.stop_container(f"harness-job-{state['id']}")
                    return {"id": state["id"], "cancel_requested": True}
                if self.active:
                    raise TaskError("One task can run at a time; check the current task first")
                if name == "revise" and (state["phase"] not in {"candidate", "failed"} or not state.get("base")):
                    raise TaskError("Task cannot be revised; check its current phase")
                if name in {"validate", "publish"} and state.get("sha") != args["sha"]:
                    raise TaskError("SHA does not match the reviewed candidate")
                if name == "validate" and state["phase"] != "candidate":
                    raise TaskError("Task has no reviewable candidate")
                if name == "publish" and (
                    state["phase"] not in {"candidate", "publishing", "published"}
                    or state.get("validated_sha") != args["sha"]
                ):
                    raise TaskError("Validate this exact candidate before publishing")
            self.active, self.cancelled = state["id"], False
            if name == "publish" and state["phase"] != "published":
                state["phase"] = "publishing"
            if name in {"revise", "validate"}:
                state.update(validated_sha=None, checks=None)
            state.update(busy=True, operation=name, last_error=None)
            save(self.task_path(state["id"]), state)
            self.pool.submit(self.run_job, state.copy(), name, args)
            return {"id": state["id"], "busy": True, "phase": state["phase"]}

    @staticmethod
    def stop_container(name):
        docker(["rm", "-f", name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)

    def start_gateway(self):
        env = {key: self.env[key] for key in ("OPENAI_API_KEY", "HARNESS_TASK_MODEL")}
        result = subprocess.run(
            ["docker", "run", *SAFE_FLAGS, "-d", "--name", self.gateway, "--network", "bridge",
             "--mount", f"type=volume,src={self.gateway},dst={GATEWAY_MOUNT}",
             "--env", "OPENAI_API_KEY", "--env", "HARNESS_TASK_MODEL", IMAGE,
             "run", "--config", "/home/agent", "--", "python3", "/home/agent/scripts/task_model.py"],
            cwd=ROOT, env={**os.environ, **env}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        if result.returncode:
            raise TaskError("Could not start the task model gateway; run just build")
        for _ in range(50):
            result = docker(
                ["exec", self.gateway, "test", "-S", f"{GATEWAY_MOUNT}/task-model.sock"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            if not result.returncode:
                return
            time.sleep(0.1)
        raise TaskError("The task model gateway did not become ready")

    def serve(self, pipe):
        for line in pipe.stdout:
            try:
                if len(line) > MAX_REQUEST:
                    raise TaskError("Task request too large")
                response = self.call(json.loads(line))
            except TaskError as error:
                response = {"error": str(error)}
            except (OSError, KeyError, TypeError, ValueError):
                response = {"error": "Could not read the task request or state"}
            try:
                send(pipe.stdin, response)
            except (OSError, ValueError):
                break

    def close(self):
        with self.condition:
            self.cancelled = True
            if self.active:
                self.stop_container(f"harness-job-{self.active}")
        self.pool.shutdown()
        self.stop_container(self.gateway)
        docker(["volume", "rm", self.gateway], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def main(args):
    config = subprocess.run([*COMPOSE, "config", "--format", "json"], cwd=ROOT,
                            capture_output=True, check=False)
    if config.returncode:
        raise TaskError("Could not resolve Docker Compose configuration; check .env and run docker compose config --quiet")
    env = json.loads(config.stdout)["services"]["opencode-sandbox"]["environment"]
    if not env.get("HARNESS_TASK_MODEL"):
        return subprocess.call([*COMPOSE, "run", "--rm", "--service-ports", "opencode-sandbox", *args], cwd=ROOT)
    runner = Runner(env)
    coordinator = f"harness-coordinator-{runner.session}"
    frontend = bridge = server = None
    try:
        runner.start_gateway()
        frontend = subprocess.Popen(
            [*COMPOSE, "-f", "docker-compose.tasks.yml", "run", "--rm", "--service-ports",
             "--name", coordinator, "opencode-sandbox", *args], cwd=ROOT,
        )
        for _ in range(120):
            if frontend.poll() is not None:
                return frontend.returncode
            result = docker(["inspect", "-f", "{{.State.Running}}", coordinator],
                            capture_output=True, text=True)
            if result.stdout.strip() == "true":
                break
            time.sleep(0.2)
        else:
            raise TaskError("The coordinator container did not start")
        bridge = subprocess.Popen(
            ["docker", "exec", "-i", coordinator, "devbox", "run", "--config", "/home/agent", "--",
             "python3", "/home/agent/scripts/task_control.py", "bridge"],
            cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        )
        server = threading.Thread(target=runner.serve, args=(bridge,), daemon=True)
        server.start()
        return frontend.wait()
    finally:
        if frontend and frontend.poll() is None:
            runner.stop_container(coordinator)
            frontend.wait()
        if bridge:
            bridge.terminate()
            bridge.wait()
        if server:
            server.join(timeout=20)
        runner.close()


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    try:
        sys.exit(main(sys.argv[1:]))
    except TaskError as error:
        sys.exit(str(error))
    except KeyboardInterrupt:
        sys.exit(130)
