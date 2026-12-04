"""Local MCP tools and a Docker-exec bridge to the host task runner."""

import http.client
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


PORT = 19878
MAX_REQUEST = 128 * 1024
STRING = {"type": "string", "minLength": 1}
TOOLS = {
    "start": ("Start an isolated implementation in a manifest repository.", {
        "repo": STRING, "branch": STRING, "brief": STRING,
    }, ["repo", "branch", "brief"]),
    "status": ("Wait up to 15 seconds for a task update; returns the candidate diff when ready.", {
        "id": STRING,
    }, ["id"]),
    "revise": ("Resume the worker in its existing checkout with a correction.", {
        "id": STRING, "brief": STRING,
    }, ["id", "brief"]),
    "validate": ("Run repository checks on the exact candidate in an isolated container.", {
        "id": STRING, "sha": STRING, "checks": {
            "type": "array", "minItems": 1, "maxItems": 8,
            "items": {"type": "array", "minItems": 1, "items": STRING},
        },
    }, ["id", "sha", "checks"]),
    "publish": ("Push the reviewed, validated SHA and open or recover its draft.", {
        "id": STRING, "sha": STRING, "title": STRING, "body": {"type": "string"},
    }, ["id", "sha", "title", "body"]),
    "cancel": ("Stop an active task and preserve its checkout.", {"id": STRING}, ["id"]),
}


def send(stream, value):
    print(json.dumps(value, ensure_ascii=True), file=stream, flush=True)


def bridge():
    """Run on the coordinator's loopback; Docker exec carries stdin/stdout to the host."""
    exchange = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        timeout = 25

        def log_message(self, *_):
            pass

        def do_GET(self):
            self.send_response(204 if self.path == "/health" else 404)
            self.end_headers()

        def do_POST(self):
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if self.path != "/call" or not 0 < size <= MAX_REQUEST:
                    self.send_error(400)
                    return
                request = json.loads(self.rfile.read(size))
                with exchange:
                    send(sys.stdout, request)
                    response = sys.stdin.readline().encode()
                if not response:
                    self.send_error(503)
                    return
            except (OSError, ValueError):
                self.send_error(503)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

    with ThreadingHTTPServer(("127.0.0.1", PORT), Handler) as server:
        server.serve_forever()


def call(name, arguments):
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=25)
    try:
        conn.request("POST", "/call", json.dumps({"method": name, "args": arguments}))
        response = conn.getresponse()
        if response.status != 200:
            return {"error": "The host task runner did not respond."}
        return json.load(response)
    except (OSError, ValueError, http.client.HTTPException):
        return {"error": "The host task runner is unavailable."}
    finally:
        conn.close()


def mcp():
    for line in sys.stdin:
        try:
            request = json.loads(line)
        except ValueError:
            continue
        if "id" not in request:
            continue
        result = {"jsonrpc": "2.0", "id": request["id"]}
        match request.get("method"):
            case "initialize":
                result["result"] = {
                    "protocolVersion": request["params"]["protocolVersion"],
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "harness-task", "version": "1.0.0"},
                }
            case "ping":
                result["result"] = {}
            case "tools/list":
                result["result"] = {"tools": [
                    {"name": name, "description": description, "inputSchema": {
                        "type": "object", "properties": properties,
                        "required": required, "additionalProperties": False,
                    }}
                    for name, (description, properties, required) in TOOLS.items()
                ]}
            case "tools/call":
                params = request.get("params", {})
                payload = call(params.get("name"), params.get("arguments", {}))
                result["result"] = {
                    "content": [{"type": "text", "text": json.dumps(payload)}],
                    "isError": "error" in payload,
                }
            case _:
                result["error"] = {"code": -32601, "message": "Method not found"}
        send(sys.stdout, result)


if __name__ == "__main__":
    {"bridge": bridge, "mcp": mcp}[sys.argv[1]]()
