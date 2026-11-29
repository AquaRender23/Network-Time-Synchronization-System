#!/usr/bin/env bash
# 15-second demo WITHOUT Mininet: real UDP server + 3 clients on loopback with known artificial offsets.
# (Proves the protocol and algorithm; it does not exercise SDN. Use the Mininet scripts for that.)
cd "$(dirname "$0")/.."
python3 src/time_server.py --bind 127.0.0.1 --clock-offset-ms 1500 --log results/live/server.log >/dev/null 2>&1 &
SRV=$!
sleep 0.5
for spec in "c1 0" "c2 800" "c3 -2500"; do
  set -- $spec
  python3 src/time_client.py --id "$1" --server 127.0.0.1 --clock-offset-ms "$2" --duration 10 --interval 0.5 \
      --csv "results/live/client_$1.csv" &
done
wait %2 %3 %4 2>/dev/null
kill $SRV 2>/dev/null
echo "CSV files in results/live/"
