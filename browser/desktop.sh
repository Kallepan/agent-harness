#!/usr/bin/env bash
set -euo pipefail

profile=$(mktemp -d)
trap 'kill $(jobs -pr) 2>/dev/null || true; wait' EXIT
trap 'exit 143' TERM
trap 'exit 130' INT

Xtigervnc "$DISPLAY" -geometry 1440x900 -depth 24 -nolisten tcp \
    -interface 127.0.0.1 -rfbport 5900 -SecurityTypes None \
    -AcceptCutText -SendCutText -AcceptSetDesktopSize=0 &
for ((i = 0; i < 50; i++)); do
    if xdpyinfo >/dev/null 2>&1; then break; fi
    sleep 0.1
done
xdpyinfo >/dev/null
openbox &
websockify --web /usr/share/novnc 0.0.0.0:6081 127.0.0.1:5900 &

chromium=$(node -p "require('/opt/browser/node_modules/playwright').chromium.executablePath()")
"$chromium" --user-data-dir="$profile" --remote-debugging-address=127.0.0.1 \
    --remote-debugging-port=9222 --no-first-run --no-default-browser-check \
    --disable-background-networking --disable-quic --disable-setuid-sandbox \
    --proxy-server=http://browser-egress:3128 '--proxy-bypass-list=<-loopback>' \
    --force-webrtc-ip-handling-policy=disable_non_proxied_udp \
    --start-maximized about:blank &

/opt/browser/node_modules/.bin/playwright-mcp \
    --host 0.0.0.0 --port 8931 --allowed-hosts browser-desktop \
    --cdp-endpoint http://127.0.0.1:9222 --no-webmcp --ignore-roots \
    --image-responses allow --codegen none --output-max-size 20000000 &

# If any component exits, stop the desktop instead of silently degrading.
wait -n
