#!/bin/sh
set -eu
url="${DSH_PUBLIC_URL:-http://127.0.0.1:3080}"
escaped=$(printf '%s' "$url" | sed 's/\\/\\\\/g; s/"/\\"/g')
printf 'window.__DSH_URL__="%s";\n' "$escaped" > /usr/share/nginx/html/dsh-config.js
exec nginx -g 'daemon off;'
