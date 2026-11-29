#!/usr/bin/env bash
# Installs everything needed on Ubuntu (20.04/22.04/24.04). Run as a normal user (uses sudo for apt).
# It only ADDS packages and a project-local virtualenv; it does not edit system configuration files.
set -euo pipefail
cd "$(dirname "$0")/.."

echo "[1/3] apt packages: Mininet, Open vSwitch, iproute2 (tc), python venv"
sudo apt-get update
sudo apt-get install -y mininet openvswitch-switch iproute2 python3-venv python3-pip git
sudo systemctl enable --now openvswitch-switch 2>/dev/null || sudo service openvswitch-switch start || true

echo "[2/3] project virtualenv with the SDN controller (Ryu, falling back to os-ken)"
python3 -m venv .venv
# shellcheck disable=SC1091
source .venv/bin/activate
pip install --upgrade pip wheel "setuptools<66" >/dev/null
pip install matplotlib
if pip install ryu "eventlet==0.30.2"; then
    echo "Ryu installed."
else
    echo "Ryu failed to install on this Python version -> installing os-ken (maintained Ryu fork)."
    pip install os-ken
fi

echo "[3/3] sanity checks"
python3 --version
ovs-vsctl --version | head -1
sudo ovs-vsctl show >/dev/null && echo "Open vSwitch daemon is running"
sudo mn --version
command -v ryu-manager || command -v osken-manager
echo "Install done. Next: scripts/run_tests.sh unit"
