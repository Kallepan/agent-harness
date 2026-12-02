#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
compose=(docker compose -f docker-compose.yml -f docker-compose.browser.yml)
services=(browser-gateway browser-desktop browser-egress)

if [[ ${1:-} == --stop ]]; then
    "${compose[@]}" rm --stop --force "${services[@]}"
    exit
fi

# The viewer port and desktop are shared across launches in this checkout.
if [[ -n $("${compose[@]}" ps --all -q "${services[@]}") ]]; then
    printf 'A browser already exists. Close its session or run just stop-browser first.\n' >&2
    exit 1
fi
if [[ ! -t 0 || ! -t 1 ]]; then
    printf 'Run just start-browser from a terminal to receive the one-time viewer password.\n' >&2
    exit 1
fi

password=$(openssl rand -hex 16)
BROWSER_VIEWER_HASH=$(printf '%s\n' "$password" | openssl passwd -apr1 -stdin)
export BROWSER_VIEWER_HASH
trap '"${compose[@]}" rm --stop --force "${services[@]}" >/dev/null' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

if ! "${compose[@]}" up --detach --build --wait --wait-timeout 60 browser-gateway; then
    "${compose[@]}" logs --tail 20 "${services[@]}" >&2
    exit 1
fi
printf '\nBrowser viewer: http://127.0.0.1:6080/vnc.html\nUsername: browser\nSession password: %s\n\n' "$password"
unset password BROWSER_VIEWER_HASH
read -r -p 'Open the viewer, then press Enter to launch OpenCode. ' _
"${compose[@]}" run --rm --no-deps --service-ports opencode-sandbox "$@"
