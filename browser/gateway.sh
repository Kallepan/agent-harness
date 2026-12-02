#!/bin/sh
set -eu

: "${BROWSER_VIEWER_HASH:?Start the browser with just start-browser}"
umask 077
printf 'browser:%s\n' "$BROWSER_VIEWER_HASH" > /tmp/viewer.htpasswd
unset BROWSER_VIEWER_HASH
exec nginx -g 'daemon off;'
