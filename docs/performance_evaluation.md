# Performance evaluation methodology

## Experimental conditions (defaults from `config/settings.json`)

| Parameter | Value |
|---|---|
| Topology | 1 OVS switch, server `srv`, clients `c1..c3`, background host `bg` |
| Bottleneck | switch → server port, OVS htb QoS max-rate 10 Mbps |
| Base one-way delay | 1 ms on every host interface (tc netem) |
| Sync interval / timeout / retries | 0.25 s (experiments) / 1.0 s / 2 retries (3 attempts per round) |
| Clock filter | min-RTT of last 8 samples |
| Server reference offset | +1500 ms; client artificial offsets 0 / +800 / −2500 ms (scenario 3: 0 / +5000 / −3000) |
| Background load | UDP 1200-byte datagrams, 20 Mbps offered into the 10 Mbps bottleneck |

## Definitions

Timestamps: T1 (client send), T2 (server receive), T3 (server send), T4 (client receive), in ns.

* **RTT** = (T4 − T1) − (T3 − T2)  (network delay only; server processing excluded)
* **Offset** = ((T2 − T1) + (T3 − T4)) / 2  (server − client; positive = server ahead)
* **Offset error theory**: Offset = θ + (d₁ − d₂)/2, so |error| ≤ RTT/2 and = 0 for symmetric paths.
* **True offset θ** = server artificial offset − client artificial offset (all hosts share one kernel clock).
* **Raw error** of a sample = Offset − θ.  **Logical-clock error** = applied_offset − θ (applied = offset of the min-RTT sample in the window). Reported as absolute values.
* **Attempt**: one request datagram. **Round**: first attempt + ≤ `max_retries` retries.
* **Timeout rate** = attempts with status `timeout`/`unreachable` ÷ attempts (≈ request or response loss/delay beyond 1 s).
* **Round success rate** = rounds with ≥ 1 `ok` attempt ÷ rounds (what retries buy you).
* **Percentiles**: linear interpolation over `ok` attempts. p95/p99 are only quoted when there are enough samples (the table shows the attempt count; with ~180 attempts p99 rests on ~2 samples—treat it as indicative).
* **Recovery time** (after `event_end`): seconds until the first attempt of the first run of 3 consecutive `ok` attempts with RTT ≤ max(2 × baseline p50, baseline p50 + 2 ms). Baseline = client's median RTT before the event. `0` means it was already healthy at the event end.
* **Phases**: `pre` (before `event_begin`), `during`, `post` (after `event_end`), pooled over clients unless a client is named.

## Wall clock vs monotonic clock

`time.time_ns()` (wall clock) provides T1..T4 because the *time of day* is what is being synchronised. `time.monotonic_ns()` cannot jump when a clock is corrected, so it drives timeouts and gives an independent local RTT (`mono_rtt_ms` column) as a cross-check of the wall-clock RTT.

## Outputs

`python3 src/analyze_results.py` produces, from the raw CSVs only:

* `results/summary.csv` / `summary.md` – statistics per scenario, phase and client
* `results/recovery.csv` – recovery times
* `results/plots/<scenario>.png` – RTT, raw error and logical error vs time with event shading and policy-change markers
* `results/plots/comparison_priority.png` – none vs priority vs auto during congestion
* `results/plots/recovery_times.png`

## Interpreting the SDN comparison honestly

Run scenarios 5, 6 and 7 (same load, different policy) and compare the *during* rows. Report what you measure. Single runs are noisy; for a stronger claim repeat the scenarios several times and compare medians (the runner can be re-invoked with `--only 5 6 7 --out results_run2`).

### If the improvement is not observed — checklist of likely reasons

1. **QoS not active**: `tc -s class show dev s1-eth1` must show htb classes. OVS QoS needs the *kernel* datapath; with the userspace datapath it silently does nothing.
2. **Not congested**: the offered load must exceed the QoS max-rate (check bg sink log and `queue-stats`); if the link is not saturated both policies look identical.
3. **Contention is not on the prioritised hop**: only the switch→server egress is rate-limited. Queueing on host-side qdiscs (netem on `bg`/clients) is not affected by OpenFlow.
4. **Large buffer in the bottleneck**: if queue 0 and queue 1 share a deep buffer upstream of htb, delay can stay high even with priority. Check `tc -s qdisc`.
5. **htb semantics**: `priority` is applied only among classes that are allowed to borrow; verify min/max rates are as configured (`ovs-vsctl list queue`).
6. **Controller not applying `set_queue`**: `ovs-ofctl dump-flows s1` must show `set_queue:1` for the sync flows in priority mode.
7. **Ground-truth error vs RTT**: priority reduces RTT and loss; it need not reduce *offset error* much, because error depends on **asymmetry**, not on the absolute delay. A symmetric congested path still gives a correct offset, just with more jitter. Do not claim an error improvement without data.

## Limitations

* Measured values depend on the VM (CPU scheduling, virtio). Mininet is an emulation, so timings carry emulator jitter (sub-ms to a few ms).
* OpenFlow rules give *classification*; guarantees/priority come from OVS htb queues. No bandwidth guarantee is claimed beyond what the queue configuration provides.
* Congestion is created in the request direction only (towards the server). Reverse-path congestion is not modelled.
* A step correction model is used (the applied offset jumps to the best recent sample); there is no drift model or slewing, because the emulated hosts share one oscillator.
