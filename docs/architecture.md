# Architecture

## 1. Components and responsibilities

| Component | File | Runs on | Responsibility |
|---|---|---|---|
| Reference time server | `src/time_server.py` | Mininet host `srv` (10.0.0.1) | Receives `SYNC_REQ`, stamps T2/T3 from its (artificially offset) reference clock, replies `SYNC_RESP`. Stateless per client. |
| Time client | `src/time_client.py` (+ `clock_sync.py`) | `c1..cN` (10.0.0.11..) | Periodic rounds, T1/T4 stamping, RTT/offset maths, min-RTT clock filter, logical clock, retries, CSV. |
| Protocol | `src/time_protocol.py` | both | JSON message format + strict validation. |
| Sync maths | `src/clock_sync.py` | client | `compute_rtt_offset`, `ClockSync`, `OffsetClock`. |
| SDN controller | `sdn/controller.py`, `sdn/policy.py` | host (Ryu, port 6653) | L2 learning, UDP-port classification flows, `set_queue` priority policy, auto policy from port stats, stats collection, policy log. |
| Topology | `topology/mininet_topology.py` | host (root) | 1 OVS switch, `srv`, `c1..cN`, `bg`; OVS QoS queues; `tc netem` delay; CLI helpers. |
| Experiment runner | `topology/run_experiments.py` | host (root) | Runs the 9 scenarios with real processes on Mininet hosts, writes raw CSVs. |
| Background load | `src/traffic_gen.py` | `bg` -> `srv` | UDP flood (paced) + sink, to create congestion. |
| Monitoring | `src/dashboard.py`, `src/analyze_results.py`, `src/metrics.py` | host | Live terminal table; summaries, recovery times, graphs. |

## 2. Topology

```
                       +-----------------------------+
   c1 10.0.0.11 ---p2--|                             |
   c2 10.0.0.12 ---p3--|      s1  (Open vSwitch)     |--p1--- srv 10.0.0.1
   c3 10.0.0.13 ---p4--|      OpenFlow 1.3           |         (time server :5005
   bg 10.0.0.100 --p5--|      failMode=secure        |          bg sink     :6000)
                       +--------------+--------------+
                                      | OpenFlow (TCP 6653)
                              +-------+--------+
                              |  Ryu controller |  sdn/controller.py
                              +-----------------+
```

* All client and background traffic converges on **port p1 (s1-eth1, switch -> server)**. That egress port is the bottleneck: it has an OVS `linux-htb` QoS capped at `link_bandwidth_mbps` (10 Mbps default).
* Every switch port has two queues: **queue 0** best effort (background and default), **queue 1** time-sync (`min-rate` = `sync_queue_min_mbps`, higher htb priority).
* Delay is injected with `tc netem` on host interfaces (egress). Delaying a client delays its *requests* only, so the path becomes **asymmetric on purpose**.
* `failMode=secure`: with no controller the switch forwards nothing, proving that connectivity really comes from the controller's flows.

## 3. Message sequence (one round)

```
 client c1                         network (s1)                        server srv
    | T1 = wall_c1()                                                        |
    |--- SYNC_REQ {client_id, req_id, t1} --------------------------------->|
    |        (UDP dst port 5005 -> controller flow: queue 1 in priority mode)|
    |                                                    T2 = wall_srv()     |
    |                                                    T3 = wall_srv()     |
    |<-- SYNC_RESP {client_id, req_id, t1, t2, t3} --------------------------|
    | T4 = wall_c1()                                                        |
    | validate (source, type, client_id, req_id, t1 echo)                   |
    | RTT = (T4-T1)-(T3-T2);  Offset = ((T2-T1)+(T3-T4))/2                  |
    | ClockSync.add_sample -> applied_offset -> logical clock               |
    | timeout (monotonic clock) -> retry with NEW req_id, max_retries times |
```

## 4. How the application and the SDN network interact (integration)

1. **Classification by application port**: the controller recognises the synchronisation protocol purely by its UDP port (`sync_port`, both directions) and installs dedicated flows (priority 100) per destination MAC, separate from background flows (priority 90) and plain L2 (priority 10).
2. **Treatment**: in `priority` mode those flows add `set_queue(1)`, steering sync datagrams into the OVS queue configured by the topology script. In `none` mode the same flows only count/forward, so before/after counters are comparable.
3. **Dynamic behaviour**: the controller polls port statistics each second. In `auto` mode it computes `utilisation = max port TX rate / link capacity` and enables priority above 70 % (and disables it after 3 intervals below 30 %). A manual request (`policy none|priority|auto`, through a small JSON file) is also honoured. Each change re-installs the flows and is logged with the counters at that moment (`results/controller/policy_events.csv`).
4. **Evidence**: `ovs-ofctl dump-flows/queue-stats` snapshots are saved before/during/after each scenario (`switch_dumps.txt`).

Application-level correction (client logical clock) and network-level prioritisation are deliberately independent: the client works with or without SDN; SDN only improves the conditions (RTT/loss) under which the maths runs.

## 5. Clock model and ground truth

* Each process reads `time.time_ns()` plus its own configured artificial offset (`OffsetClock`). The real OS clock is never modified.
* All Mininet hosts share one kernel clock, so the **true** offset (server − client) is exactly `server_offset − client_offset`. The runner passes the server offset to each client only to *evaluate* error; the algorithm never uses it.
* Logical clock = `wall + artificial_offset + applied_sync_offset`. Error = `applied_offset − true_offset`.

## 6. Design decisions (and why)

* **JSON over UDP**: human-readable, easy to validate and explain; the messages are < 200 bytes.
* **New `req_id` per attempt**: a late reply to an earlier attempt can never be mistaken for the current one.
* **Min-RTT filter (window 8)**: as in NTP's clock filter, the smallest-RTT sample has the smallest possible asymmetry error (≤ RTT/2). The CSV records *both* the raw per-sample error and the filtered logical-clock error so the filter's effect is visible, not hidden.
* **Single-threaded server**: one datagram = one independent exchange; a `recvfrom` loop is sufficient and avoids locking.
* **Delay on hosts, QoS on the switch**: OVS QoS (htb) owns the switch ports, so `netem` is attached to host interfaces to avoid two qdiscs fighting for one interface.
