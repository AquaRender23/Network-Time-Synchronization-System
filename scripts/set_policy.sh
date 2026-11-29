#!/usr/bin/env bash
# Ask the running controller to change the sync-traffic policy:  set_policy.sh none|priority|auto
cd "$(dirname "$0")/.."
case "${1:-}" in none|priority|auto) ;; *) echo "usage: $0 none|priority|auto"; exit 2;; esac
mkdir -p results/controller
printf '{"mode": "%s"}\n' "$1" > results/controller/policy.json.tmp && mv results/controller/policy.json.tmp results/controller/policy.json
sleep 1.5; cat results/controller/policy_state.json 2>/dev/null || echo "(no controller state file - is the controller running?)"
