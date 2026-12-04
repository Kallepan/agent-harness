#!/usr/bin/env bash
set -euo pipefail

if [[ -n ${HARNESS_BROWSER_CONFIG:-} ]]; then
    OPENCODE_CONFIG_CONTENT=$(< "$HARNESS_BROWSER_CONFIG")
    export OPENCODE_CONFIG_CONTENT
    set -- --standalone "$@"
fi

if [[ ${HARNESS_TASK_CONTROL:-} == 1 ]]; then
    python3 - <<'PY'
import socket
import time

for _ in range(120):
    try:
        with socket.create_connection(("127.0.0.1", 19878), timeout=1):
            break
    except OSError:
        time.sleep(0.25)
else:
    raise SystemExit("The host task runner did not connect")
PY
    cd /workspace
    set -- --standalone "$@"
fi

# Relay container eth0:19877 -> loopback 127.0.0.1:19876 so host-forwarded
# OAuth callbacks (Docker `-p 127.0.0.1:19876:19877`) reach OpenCode's
# loopback-only OAuth callback listener without using `network_mode: host`.
python3 - <<'PY' >/dev/null 2>&1 &
import asyncio

LISTEN_HOST = "0.0.0.0"
LISTEN_PORT = 19877
TARGET_HOST = "127.0.0.1"
TARGET_PORT = 19876

async def pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    except OSError:
        pass
    finally:
        try:
            writer.close()
        except OSError:
            pass

async def handle(client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter) -> None:
    try:
        upstream_reader, upstream_writer = await asyncio.open_connection(TARGET_HOST, TARGET_PORT)
    except OSError:
        client_writer.close()
        return
    await asyncio.gather(
        pipe(client_reader, upstream_writer),
        pipe(upstream_reader, client_writer),
    )

async def main() -> None:
    server = await asyncio.start_server(handle, LISTEN_HOST, LISTEN_PORT)
    async with server:
        await server.serve_forever()

asyncio.run(main())
PY

exec opencode "$@"
