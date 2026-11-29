#!/usr/bin/env bash
# Start the reference time server (reads config/settings.json; extra flags override it).
#   In the Mininet CLI:   srv ./scripts/run_server.sh &
#   Locally (no Mininet): ./scripts/run_server.sh --bind 127.0.0.1
cd "$(dirname "$0")/.."
exec python3 src/time_server.py "$@"
