#!/usr/bin/env bash
# Start ONE client:  run_clients.sh <client_id> <clock_offset_ms> [extra time_client.py flags]
#   In the Mininet CLI (one per host):
#       c1 ./scripts/run_clients.sh c1 0
#       c2 ./scripts/run_clients.sh c2 800
#       c3 ./scripts/run_clients.sh c3 -2500
#   or all three at once from the CLI:  c1 ./scripts/run_clients.sh c1 0 & c2 ./scripts/run_clients.sh c2 800 & c3 ./scripts/run_clients.sh c3 -2500 &
cd "$(dirname "$0")/.."
[ $# -ge 2 ] || { echo "usage: $0 <client_id> <clock_offset_ms> [flags]"; exit 2; }
ID=$1; OFF=$2; shift 2
exec python3 src/time_client.py --id "$ID" --clock-offset-ms "$OFF" --csv "results/live/client_${ID}.csv" "$@"
