#!/usr/bin/env bash
# Terminal 2: start the Mininet topology + OVS QoS and open the Mininet CLI (controller must be running).
# Inside the CLI:  policy priority | delay c1 50 | cleardelay c1 | congest 20 15 | stopcongest | flows
set -euo pipefail
cd "$(dirname "$0")/.."
exec sudo /usr/bin/env python3 topology/mininet_topology.py
