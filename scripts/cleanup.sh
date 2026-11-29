#!/usr/bin/env bash
# Stop everything and clean Mininet/OVS state. Safe to run any time (ignores errors).
sudo mn -c >/dev/null 2>&1
pkill -f ryu-manager 2>/dev/null; pkill -f osken-manager 2>/dev/null
pkill -f "src/time_server.py" 2>/dev/null; pkill -f "src/time_client.py" 2>/dev/null; pkill -f "src/traffic_gen.py" 2>/dev/null
sudo ovs-vsctl --if-exists del-br s1 2>/dev/null
sudo ovs-vsctl --all destroy qos 2>/dev/null; sudo ovs-vsctl --all destroy queue 2>/dev/null
rm -f "$(dirname "$0")/../results/controller/policy.json" "$(dirname "$0")/../results/controller/policy_state.json"
echo "cleanup done"
