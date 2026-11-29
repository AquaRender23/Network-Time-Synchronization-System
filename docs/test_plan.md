# Test plan

Run everything with `sudo python3 topology/run_experiments.py` (scenario list: `--list`). Timings come from `config/settings.json`. All numbers in the "Expected" column are **hypotheses derived from theory, not results**; actual values appear only in `results/summary.md` after you run the experiments.

| # | Scenario (results dir) | Procedure | Policy | Expected observation (hypothesis) | What is measured |
|---|---|---|---|---|---|
| 1 | `1_baseline_single_client` | c1 alone, 15 s | none | RTT ≈ 2×base delay + stack time (a few ms); error well below 1 ms (symmetric path); 0 % timeouts | RTT, offset, error |
| 2 | `2_three_clients` | c1–c3 simultaneously, 15 s | none | Same as 1; no cross-talk between clients (each matches only its own `req_id`) | per-client RTT/error, success rate |
| 3 | `3_known_offsets` | clock offsets 0 / +5000 / −3000 ms; server +1500 ms | none | Estimated offsets ≈ +1500 / −3500 / +4500 ms; abs error small regardless of offset size | offset vs ground truth |
| 4 | `4_artificial_delay` | at 10 s add +40 ms (±5 ms jitter) on c1's egress, remove at 20 s | none | c1 RTT rises by ≈ 40 ms. Because only requests are delayed, raw offset error ≈ **d/2 ≈ 20 ms** (asymmetry limit). The min-RTT filter hides this for up to 8 samples, then the window fills with biased samples. c2/c3 unaffected. After removal RTT returns within a few rounds | RTT, raw & logical error, recovery |
| 5 | `5_congestion_no_priority` | at 10 s bg floods srv:6000 at 20 Mbps (link 10 Mbps) for 15 s | none | Sync datagrams share queue 0 with the flood: RTT rises (queueing), possible timeouts/retries; error of raw samples grows | RTT percentiles, timeout %, error |
| 6 | `6_congestion_priority` | identical to 5 | priority | Sync traffic in queue 1 is served first: RTT during congestion much closer to baseline, fewer timeouts than #5. *If this is not observed, see "If the improvement is not observed" in `performance_evaluation.md`.* | same, compared with #5 |
| 7 | `7_congestion_auto` | identical to 5 | auto | Starts like #5 for ≈1–2 s until the controller sees utilisation ≥ 70 % and enables priority; then like #6. `policy_events.csv` records the switch time | RTT, timeouts, policy-change time |
| 8 | `8_policy_switch` | congestion from 10 s with priority off; at 20 s the runner requests `priority` | none → priority | RTT drops after the switch. Flow/queue counters before vs after are in `switch_dumps.txt` and `flow_stats.csv` | before/after counters and RTT |
| 9 | `9_server_outage` | server killed at 10 s, restarted at 16 s | none | Clients log `timeout` rows (3 attempts per round, then next round); logical clock is **held** at the last applied offset (no crash); after restart sync resumes within ≈ one interval/timeout | timeout rate, recovery time |

Scenario 8 additionally covers requirement 6.7 "demonstrate the controller changing a policy"; scenarios 5/6/7 cover "prioritisation disabled vs enabled"; recovery (requirement 7.8) is computed after the event end in scenarios 4–9.

## Automated tests (no Mininet needed)

`scripts/run_tests.sh unit`  (stdlib `unittest`; also works with `pytest`)

| File | Covers |
|---|---|
| `tests/test_clock_sync.py` | RTT/offset maths (symmetric, negative offset, asymmetric: error = (d1−d2)/2), min-RTT filter, expiry, logical time, percentile/summary/recovery helpers |
| `tests/test_protocol.py` | round-trips, garbage, oversize, wrong version/type, missing/ill-typed fields, `t3 < t2` |
| `tests/test_integration.py` | real UDP on loopback: known offsets, 3 concurrent clients, request loss + retries, duplicated responses, malformed datagrams, spoofed/foreign/stale replies, server unavailable then recovers |
| `tests/test_policy.py` | auto-policy hysteresis logic of the controller |

## Manual verification checklist (inside the VM)

1. `sudo ovs-ofctl -O OpenFlow13 dump-flows s1` shows priority-100 flows with `udp_dst=5005` / `udp_src=5005`; with `policy priority` they contain `set_queue:1`, with `policy none` they do not.
2. `sudo ovs-vsctl list qos` / `list queue` show the linux-htb QoS and queues 0/1; `tc -s class show dev s1-eth1` shows htb classes with byte counters.
3. During `congest 20`, `sudo ovs-ofctl -O OpenFlow13 queue-stats s1` shows bytes on queue 1 (sync) only when priority is enabled.
4. `cat results/controller/policy_events.csv` lists every change with the counters at that moment.
