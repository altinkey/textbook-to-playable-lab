#!/usr/bin/env bash
# Start the Textbook-to-Playable-Lab service on loopback only.
#
#   ./start.sh                 # http://127.0.0.1:8102
#   PORT=8103 ./start.sh       # any free loopback port
#
# The process runs in the foreground (Ctrl-C stops it); this script never
# daemonises and never binds a public interface. It refuses to start when the
# project .env has no SUBQ_API_KEY, so a boot that cannot generate is a loud
# failure instead of a half-working server. No Docker, no system Python.
#
# ENV_FILE may point at a different env file (used by tests and operators) but
# only the SUBQ_API_KEY assignment is read from it; the value is never echoed.

set -euo pipefail

cd "$(dirname "$0")"

PYTHON=".venv/bin/python"
ENV_FILE="${ENV_FILE:-.env}"
PORT="${PORT:-8102}"

fail() {
  printf 'start.sh: %s\n' "$*" >&2
  exit 1
}

case "$PORT" in
  ''|*[!0-9]*) fail "PORT must be a number, got '$PORT'." ;;
esac
if [ "$PORT" -lt 1 ] || [ "$PORT" -gt 65535 ]; then
  fail "PORT must be between 1 and 65535, got '$PORT'."
fi

[ -x "$PYTHON" ] || fail "no project interpreter at $PYTHON — create .venv and install requirements.txt first."

[ -f "$ENV_FILE" ] || fail "$ENV_FILE not found in $(pwd) — copy .env.example to .env and set a real SUBQ_API_KEY."

key="$(sed -n 's/^[[:space:]]*SUBQ_API_KEY[[:space:]]*=[[:space:]]*//p' "$ENV_FILE" | tail -n 1 | tr -d '\r')"
key="${key#\"}"; key="${key%\"}"
key="${key#\'}"; key="${key%\'}"
key="${key#"${key%%[![:space:]]*}"}"

if [ -z "$key" ]; then
  fail "SUBQ_API_KEY is missing or empty in $ENV_FILE. Put a real key there (see .env.example) and retry."
fi

printf 'start.sh: %s on http://127.0.0.1:%s (foreground; Ctrl-C to stop)\n' \
  "$("$PYTHON" -c 'from app import config; print(config.SERVICE_NAME)')" "$PORT"

exec "$PYTHON" -m uvicorn app.main:app --host 127.0.0.1 --port "$PORT" --workers 1
