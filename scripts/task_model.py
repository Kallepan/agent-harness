"""OpenAI-only gateway for the pilot. Workers reach its Unix socket with --network none."""

import asyncio
import http.client
import json
import os
import socketserver
from http.server import BaseHTTPRequestHandler
from pathlib import Path


SOCKET = Path("/home/agent/.local/state/opencode/task-model.sock")
PORT = 19880


class ModelHandler(BaseHTTPRequestHandler):
    timeout = 30

    def log_message(self, *_):
        pass

    def address_string(self):
        return "task"

    def do_POST(self):
        if self.path not in {"/v1/responses", "/v1/chat/completions"}:
            self.send_error(404)
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 8 * 1024 * 1024:
                self.send_error(413)
                return
            body = json.loads(self.rfile.read(size))
            if (not isinstance(body, dict) or body.get("model") != os.environ["HARNESS_TASK_MODEL"]
                    or any(not isinstance(tool, dict) or tool.get("type") != "function"
                           for tool in body.get("tools", []))):
                self.send_error(403)
                return
        except (ValueError, TypeError):
            self.send_error(400)
            return
        upstream = http.client.HTTPSConnection("api.openai.com", timeout=180)
        try:
            upstream.request("POST", self.path, json.dumps(body), {
                "Authorization": "Bearer " + os.environ["OPENAI_API_KEY"],
                "Content-Type": "application/json",
            })
            response = upstream.getresponse()
        except (OSError, http.client.HTTPException):
            upstream.close()
            self.send_error(502)
            return
        try:
            self.send_response(response.status)
            self.send_header("Content-Type", response.getheader("Content-Type", "application/json"))
            self.end_headers()
            while chunk := response.read1(65536):
                self.wfile.write(chunk)
        except (OSError, http.client.HTTPException):
            pass
        finally:
            upstream.close()


class ModelServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True


def serve():
    SOCKET.unlink(missing_ok=True)
    with ModelServer(str(SOCKET), ModelHandler) as server:
        SOCKET.chmod(0o600)
        server.serve_forever()


async def relay(client_reader, client_writer):
    async def copy(reader, writer):
        while chunk := await reader.read(65536):
            writer.write(chunk)
            await writer.drain()
        if writer.can_write_eof():
            writer.write_eof()

    writers = [client_writer]
    try:
        gateway_reader, gateway_writer = await asyncio.open_unix_connection(SOCKET)
        writers.append(gateway_writer)
        async with asyncio.TaskGroup() as group:
            group.create_task(copy(client_reader, gateway_writer))
            group.create_task(copy(gateway_reader, client_writer))
    except (OSError, ExceptionGroup):
        pass
    finally:
        for writer in writers:
            writer.close()


async def listen():
    return await asyncio.start_server(relay, "127.0.0.1", PORT)


if __name__ == "__main__":
    serve()
