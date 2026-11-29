#!/usr/bin/env bash
# Terminal 1: start the SDN controller (OpenFlow 1.3, listens on TCP 6653). Leave it running.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p results/controller && chmod -R a+rwX results 2>/dev/null || true
[ -d .venv ] && source .venv/bin/activate
PORT=$(python3 -c "import json;print(json.load(open('config/settings.json'))['controller']['port'])")
if command -v ryu-manager >/dev/null 2>&1; then
    exec ryu-manager --ofp-tcp-listen-port "$PORT" --verbose sdn/controller.py
elif command -v osken-manager >/dev/null 2>&1; then
    exec osken-manager --ofp-tcp-listen-port "$PORT" --verbose sdn/controller.py
else
    echo "Neither ryu-manager nor osken-manager found. Run scripts/install_ubuntu.sh" >&2; exit 1
fi
