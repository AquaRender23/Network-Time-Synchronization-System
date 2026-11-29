# Demonstration script (≈ 8–10 minutes)

Use 4 terminals in the Ubuntu VM, all in the project directory. Rehearse once beforehand and run `scripts/cleanup.sh` first.

| Step | Where | Command | Say / show |
|---|---|---|---|
| 0. Tests | T1 | `scripts/run_tests.sh unit` | "37 automated tests: maths, protocol, real UDP, loss, duplicates, spoofing." |
| 1. Controller | T1 | `scripts/start_controller.sh` | Log shows "controller up … default policy none". |
| 2. Topology | T2 | `scripts/start_topology.sh` | pingAll 0 % loss -> forwarding comes from controller flows (switch is `secure`). Mention QoS line (queue 0 best-effort, queue 1 sync). |
| 3. Server | T2 (Mininet CLI) | `srv ./scripts/run_server.sh &` | Server host with +1500 ms reference clock. |
| 4. Dashboard | T3 | `python3 src/dashboard.py --dir results/live` | Live table (run before step 5; it fills as clients write). |
| 5. Three clients | T2 | `c1 ./scripts/run_clients.sh c1 0 --quiet &` then `c2 … c2 800 --quiet &`, `c3 … c3 -2500 --quiet &` | Offsets estimated ≈ +1500 / +700 / +4000 ms, logical error ≪ 1 ms. Explain the formulas on the whiteboard. OS clocks untouched. |
| 6. Show flows | T4 | `sudo ovs-ofctl -O OpenFlow13 dump-flows s1` | Priority-100 flows `udp_dst=5005` / `udp_src=5005`, no `set_queue` yet (policy none). |
| 7. Delay | T2 | `delay c1 50` … wait 10 s … `cleardelay c1` | c1 RTT +50 ms; offset error ≈ 25 ms for raw samples: **asymmetry**. Recovery after clearing. |
| 8. Congestion, priority off | T2 | `congest 20 20` | Dashboard: RTT rises, loss appears for all clients. |
| 9. Dynamic policy change | T2 | `policy priority` | Controller log: "POLICY CHANGE none -> priority"; `dump-flows` now shows `set_queue:1`; `queue-stats` shows bytes in queue 1; RTT falls on dashboard. |
| 10. Auto mode | T2 | `policy none`, wait, `congest 20 20`, `policy auto` | Controller switches by itself when utilisation > 70 %; show `results/controller/policy_events.csv`. |
| 11. Outage | T2 | `srv pkill -f time_server.py` … 6 s … `srv ./scripts/run_server.sh &` | Clients print TIMEOUT, no crash; sync resumes. |
| 12. Results | T4 | `sudo python3 topology/run_experiments.py` (≈ 6 min; run earlier and show saved results if short on time), then `python3 src/analyze_results.py` | Open `results/summary.md` and `results/plots/comparison_priority.png`. State only what the numbers show. |

Cleanup: `exit` the Mininet CLI, then `scripts/cleanup.sh`.

Tip: if time is short, steps 0–5 plus 9 (policy change) plus a pre-run results folder satisfy every rubric row.
