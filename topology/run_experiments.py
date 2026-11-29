#!/usr/bin/env python3
"""Automated, reproducible experiment runner (run as root, controller must already be running).

    sudo python3 topology/run_experiments.py                # all scenarios
    sudo python3 topology/run_experiments.py --only 5 6     # selected scenarios
    sudo python3 topology/run_experiments.py --list

Every scenario starts REAL processes on REAL Mininet hosts (time server on srv, clients on c1..cN,
UDP background load on bg) and writes its raw measurements to results/<scenario>/ :
    client_<id>.csv   one row per request attempt          events.csv   timestamped event markers
    switch_dumps.txt  OVS flow tables / port / queue counters at key moments
    scenario.json     parameters used                      *.log        process output
Nothing in here fabricates numbers: results only come from what the clients measured.
Afterwards run:  python3 src/analyze_results.py
"""
import argparse
import csv
import json
import os
import subprocess
import sys
import time

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.join(ROOT, "topology"))
from config import load_config, project_path  # noqa: E402

import mininet_topology as mt  # noqa: E402
from mininet.log import info, setLogLevel  # noqa: E402

SCENARIOS = {
    1: ("1_baseline_single_client", "Normal synchronisation, one client"),
    2: ("2_three_clients", "Three clients synchronise simultaneously"),
    3: ("3_known_offsets", "Three clients with large, different known clock offsets"),
    4: ("4_artificial_delay", "Extra delay injected on c1 (asymmetric), then removed"),
    5: ("5_congestion_no_priority", "Background congestion, SDN priority DISABLED (baseline)"),
    6: ("6_congestion_priority", "Same congestion, SDN priority ENABLED"),
    7: ("7_congestion_auto", "Same congestion, controller decides by itself (auto policy)"),
    8: ("8_policy_switch", "Congestion starts with priority off; policy switched on mid-run"),
    9: ("9_server_outage", "Server killed for a few seconds, then restarted"),
}


class Runner:
    def __init__(self, cfg, outdir):
        self.cfg, self.outdir = cfg, outdir
        self.exp = cfg["experiments"]
        self.n_clients = cfg["network"]["client_count"]
        self.net = None
        self.server = None
        self.sink = None
        self.sdir = None
        self.events = None

    # ------------------------------------------------------------------ lifecycle
    def start(self):
        self.net = mt.build_network(self.cfg)
        self.net.start()
        mt.configure_qos(self.net, self.cfg)
        if not mt.wait_for_controller(self.cfg):
            raise SystemExit("Controller not connected. Start it first (scripts/start_controller.sh).")
        mt.apply_base_delay(self.net, self.cfg)
        loss = self.net.pingAll()
        if loss > 0:
            raise SystemExit("pingAll lost %.0f%% - forwarding not working; check the controller log" % loss)
        self.sink = mt.start_sink(self.net, self.cfg, os.path.join(self.outdir, "bg_sink.log"))
        self.start_server()
        time.sleep(1.0)

    def stop(self):
        for p in (self.server, self.sink):
            self._kill(p)
        if self.net:
            self.net.stop()

    @staticmethod
    def _kill(p):
        if p and p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout=3)
            except subprocess.TimeoutExpired:
                p.kill()

    def start_server(self):
        self._kill(self.server)          # never leave two servers bound to the same port
        self.server = mt.start_server(self.net, self.cfg, os.path.join(self.sdir or self.outdir, "server.log"))

    # ------------------------------------------------------------------ scenario helpers
    def begin(self, name, desc, policy, extra=None):
        self.sdir = os.path.join(self.outdir, name)
        os.makedirs(self.sdir, exist_ok=True)
        info("\n=== %s: %s (policy=%s)\n" % (name, desc, policy))
        mt.set_policy(self.cfg, policy)
        time.sleep(1.5)
        self.events = open(os.path.join(self.sdir, "events.csv"), "w", newline="")
        csv.writer(self.events).writerow(["ts_epoch", "label"])
        self.start_server()      # fresh server log per scenario
        time.sleep(0.5)
        with open(os.path.join(self.sdir, "scenario.json"), "w") as fh:
            json.dump({"name": name, "description": desc, "policy": policy, "extra": extra or {},
                       "server_reference_offset_ms": self.cfg["server"]["reference_offset_ms"],
                       "client_interval_s": self.exp["client_interval_s"],
                       "link_bandwidth_mbps": self.cfg["network"]["link_bandwidth_mbps"],
                       "base_delay_ms": self.cfg["network"]["base_delay_ms"]}, fh, indent=2)
        mt.dump_switch(os.path.join(self.sdir, "switch_dumps.txt"), "scenario start, policy=" + policy)

    def mark(self, label):
        csv.writer(self.events).writerow(["%.6f" % time.time(), label])
        self.events.flush()
        info("    [event] %s\n" % label)

    def finish(self):
        mt.dump_switch(os.path.join(self.sdir, "switch_dumps.txt"), "scenario end")
        self.events.close()

    def launch_clients(self, names, duration, tag, offsets_ms=None):
        offs = offsets_ms or self.cfg["client"]["clock_offsets_ms"]
        procs = []
        for i, name in enumerate(names):
            cmd = ["python3", os.path.join(ROOT, "src", "time_client.py"), "--id", name,
                   "--server", self.cfg["network"]["server_ip"], "--port", str(self.cfg["network"]["sync_port"]),
                   "--interval", str(self.exp["client_interval_s"]), "--clock-offset-ms", str(offs[i]),
                   "--truth-server-offset-ms", str(self.cfg["server"]["reference_offset_ms"]),
                   "--duration", str(duration), "--csv", os.path.join(self.sdir, "client_%s.csv" % name),
                   "--tag", tag, "--quiet", "--log", os.path.join(self.sdir, "client_%s.log" % name)]
            out = open(os.path.join(self.sdir, "client_%s.out" % name), "w")
            procs.append(self.net.get(name).popen(cmd, stdout=out, stderr=subprocess.STDOUT))
        self.mark("clients_start")
        return procs

    def wait_clients(self, procs, duration):
        for p in procs:
            try:
                p.wait(timeout=duration + 15)
            except subprocess.TimeoutExpired:
                self._kill(p)
        self.mark("clients_end")

    @staticmethod
    def at(t0, rel):
        """Sleep until `rel` seconds after t0."""
        delta = t0 + rel - time.time()
        if delta > 0:
            time.sleep(delta)

    def clients(self, n):
        return ["c%d" % i for i in range(1, n + 1)]

    # ------------------------------------------------------------------ scenarios
    def s1(self):
        name, desc = SCENARIOS[1]
        d = self.exp["short_duration_s"]
        self.begin(name, desc, "none")
        ps = self.launch_clients(["c1"], d, name)
        self.wait_clients(ps, d)
        self.finish()

    def s2(self):
        name, desc = SCENARIOS[2]
        d = self.exp["short_duration_s"]
        self.begin(name, desc, "none")
        ps = self.launch_clients(self.clients(3), d, name)
        self.wait_clients(ps, d)
        self.finish()

    def s3(self):
        name, desc = SCENARIOS[3]
        d = self.exp["short_duration_s"]
        offs = self.exp["offset_scenario_clock_offsets_ms"]
        self.begin(name, desc, "none", {"client_offsets_ms": offs})
        ps = self.launch_clients(self.clients(3), d, name, offs)
        self.wait_clients(ps, d)
        self.finish()

    def s4(self):
        name, desc = SCENARIOS[4]
        e = self.exp["delay_scenario"]
        self.begin(name, desc, "none", e)
        c1 = self.net.get("c1")
        t0 = time.time()
        ps = self.launch_clients(self.clients(3), e["duration_s"], name)
        self.at(t0, e["begin_s"])
        mt.inject_delay(c1, self.cfg, e["added_delay_ms"], e["jitter_ms"])
        self.mark("event_begin delay +%dms on c1" % e["added_delay_ms"])
        self.at(t0, e["end_s"])
        mt.clear_delay(c1, self.cfg)
        self.mark("event_end delay removed")
        self.wait_clients(ps, e["duration_s"])
        self.finish()

    def _congestion(self, scen_id, policy):
        name, desc = SCENARIOS[scen_id]
        e = self.exp["congestion_scenario"]
        self.begin(name, desc, policy, e)
        t0 = time.time()
        ps = self.launch_clients(self.clients(3), e["duration_s"], name)
        self.at(t0, e["begin_s"])
        bg = mt.start_background(self.net, self.cfg, e["background_rate_mbps"], e["end_s"] - e["begin_s"],
                                 os.path.join(self.sdir, "bg_sender.log"))
        self.mark("event_begin congestion %.0f Mbps offered" % e["background_rate_mbps"])
        self.at(t0, e["begin_s"] + 5)
        mt.dump_switch(os.path.join(self.sdir, "switch_dumps.txt"), "during congestion")
        self.at(t0, e["end_s"])
        self._kill(bg)
        self.mark("event_end congestion stopped")
        self.wait_clients(ps, e["duration_s"])
        self.finish()

    def s5(self):
        self._congestion(5, "none")

    def s6(self):
        self._congestion(6, "priority")

    def s7(self):
        self._congestion(7, "auto")

    def s8(self):
        name, desc = SCENARIOS[8]
        e = self.exp["policy_switch_scenario"]
        self.begin(name, desc, "none", e)
        t0 = time.time()
        ps = self.launch_clients(self.clients(3), e["duration_s"], name)
        self.at(t0, e["begin_s"])
        bg = mt.start_background(self.net, self.cfg, e["background_rate_mbps"], e["end_s"] - e["begin_s"],
                                 os.path.join(self.sdir, "bg_sender.log"))
        self.mark("event_begin congestion (priority OFF)")
        self.at(t0, e["switch_s"] - 0.5)
        mt.dump_switch(os.path.join(self.sdir, "switch_dumps.txt"), "BEFORE policy change")
        self.at(t0, e["switch_s"])
        mt.set_policy(self.cfg, "priority")
        self.mark("policy_change none->priority")
        self.at(t0, e["switch_s"] + 3)
        mt.dump_switch(os.path.join(self.sdir, "switch_dumps.txt"), "AFTER policy change")
        self.at(t0, e["end_s"])
        self._kill(bg)
        self.mark("event_end congestion stopped")
        self.wait_clients(ps, e["duration_s"])
        self.finish()

    def s9(self):
        name, desc = SCENARIOS[9]
        e = self.exp["outage_scenario"]
        self.begin(name, desc, "none", e)
        t0 = time.time()
        ps = self.launch_clients(self.clients(3), e["duration_s"], name)
        self.at(t0, e["begin_s"])
        self._kill(self.server)
        self.mark("event_begin server killed")
        self.at(t0, e["end_s"])
        self.start_server()
        self.mark("event_end server restarted")
        self.wait_clients(ps, e["duration_s"])
        self.finish()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", nargs="*", type=int, help="scenario numbers to run (default: all)")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--out", default=None, help="output directory (default: results/)")
    a = ap.parse_args()
    if a.list:
        for k, (n, d) in SCENARIOS.items():
            print("%d  %-28s %s" % (k, n, d))
        return
    if os.geteuid() != 0:
        sys.exit("Run with sudo (Mininet needs root).")
    cfg = load_config()
    outdir = project_path(a.out or cfg["experiments"]["output_dir"])
    os.makedirs(outdir, exist_ok=True)
    setLogLevel("info")
    runner = Runner(cfg, outdir)
    runner.start()
    try:
        for k in (a.only or sorted(SCENARIOS)):
            getattr(runner, "s%d" % k)()
        mt.set_policy(cfg, "none")
    finally:
        runner.stop()
    info("\n*** Done. Analyse with: python3 src/analyze_results.py\n")


if __name__ == "__main__":
    main()
