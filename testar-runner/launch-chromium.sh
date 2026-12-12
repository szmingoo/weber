#!/bin/sh
# The Dockerfile uses the .exe suffix that TESTAR 2.8.20 expects for a browser binary.
exec /usr/bin/chromium --no-sandbox "$@"
