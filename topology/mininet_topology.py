#!/usr/bin/env python3
"""Mininet topology for the Network Time Synchronisation project (run as root).

          c1 ---\\
          c2 ----+--- s1 (OVS, OpenFlow 1.3) ---- srv  (time server + background sink)
          c3 ---/      |
          bg  ---------+            s1 is controlled by the remote Ryu controller (127.0.0.1:6653)

Link bandwidth: every switch port gets an OVS linux-htb QoS with max-rate = link_bandwidth_mbps and two
queues:  queue 0 = default/best effort,  queue 1 = time-sync (min-rate guaranteed, higher priority).
Because all clients + the bg host converge on the single switch->srv port, that port is the bottleneck.
Delay is added with `tc netem` on the HOST interfaces (egress), so it is asymmetric by construction:
adding delay on a client delays its REQUESTS only. That is deliberate - it lets us show the
asymmetry error (= added_delay / 2).

Interactive use:   sudo python3 topology/mininet_topology.py            (drops into a Mininet CLI)
Extra CLI commands:  policy none|priority|auto | delay <host> <ms> | cleardelay <host>
                     congest <rate_mbps> [seconds] | stopcongest | flows
"""
import json
import os
import subprocess
import sys
import time

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "src"))
from config import client_ip, load_config, project_path  # noqa: E402

from mininet.cli import CLI  # noqa: E402
from mininet.log import info, setLogLevel  # noqa: E402
from mininet.net import Mininet  # noqa: E402
from mininet.node import OVSKernelSwitch, RemoteController  # noqa: E402
from mininet.topo import Topo  # noqa: E402

SW = "s1"


def mac_for(idx):
    return "00:00:00:00:00:%02x" % idx


class TimeSyncTopo(Topo):
    def build(self, cfg=None):
        n = cfg["network"]
        s1 = self.addSwitch(SW, protocols="OpenFlow13", failMode="secure")   # secure: no controller -> no forwarding
        self.addHost("srv", ip=n["server_ip"] + "/24", mac=mac_for(1))
        self.addLink(s1, "srv")                                              # s1-eth1 = server port
        for i in range(1, n["client_count"] + 1):
            self.addHost("c%d" % i, ip=client_ip(cfg, i) + "/24", mac=mac_for(10 + i))
            self.addLink(s1, "c%d" % i)
        self.addHost("bg", ip=n["bg_ip"] + "/24", mac=mac_for(100))
        self.addLink(s1, "bg")


def build_network(cfg):
    ctl = cfg["controller"]
    net = Mininet(topo=TimeSyncTopo(cfg=cfg), switch=OVSKernelSwitch, controller=None,
                  autoSetMacs=False, autoStaticArp=False)
    net.addController("c0", controller=RemoteController, ip=ctl["ip"], port=ctl["port"])
    return net


# ---------------------------------------------------------------------------------- QoS (OVS)
def _run(cmd, check=False):
    return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, check=check)


def configure_qos(net, cfg):
    """Create linux-htb QoS with queue 0 (default) and queue 1 (sync, prioritised) on every switch port."""
    n = cfg["network"]
    bw = int(n["link_bandwidth_mbps"] * 1e6)
    sync_min = int(n["sync_queue_min_mbps"] * 1e6)
    bg_min = max(bw // 10, 100000)
    sw = net.get(SW)
    for intf in sw.intfList():
        if intf.name == "lo":
            continue
        cmd = ["ovs-vsctl", "--", "set", "port", intf.name, "qos=@q",
               "--", "--id=@q", "create", "qos", "type=linux-htb", "other-config:max-rate=%d" % bw,
               "queues:0=@q0", "queues:1=@q1",
               "--", "--id=@q0", "create", "queue", "other-config:min-rate=%d" % bg_min,
               "other-config:max-rate=%d" % bw, "other-config:priority=2",
               "--", "--id=@q1", "create", "queue", "other-config:min-rate=%d" % sync_min,
               "other-config:max-rate=%d" % bw, "other-config:priority=1"]
        r = _run(cmd)
        if r.returncode != 0:
            raise RuntimeError("ovs-vsctl QoS setup failed on %s: %s\n"
                               "(QoS needs the OVS KERNEL datapath; see README troubleshooting)" % (intf.name, r.stdout))
    info("*** OVS QoS configured on switch ports: max %.0f Mbps; queue0 best-effort, queue1 sync "
         "(min %.0f Mbps, higher priority)\n" % (bw / 1e6, sync_min / 1e6))


# ---------------------------------------------------------------------------------- delay / loss (tc netem)
def set_netem(host, delay_ms, jitter_ms=0.0, loss_pct=0.0):
    intf = host.defaultIntf().name
    cmd = "tc qdisc replace dev %s root netem delay %.3fms" % (intf, delay_ms)
    if jitter_ms:
        cmd += " %.3fms" % jitter_ms
    if loss_pct:
        cmd += " loss %.2f%%" % loss_pct
    out = host.cmd(cmd)
    if out.strip():
        info("tc warning on %s: %s\n" % (host.name, out.strip()))


def apply_base_delay(net, cfg):
    base = cfg["network"]["base_delay_ms"]
    for h in net.hosts:
        set_netem(h, base)


def inject_delay(host, cfg, extra_ms, jitter_ms=0.0):
    set_netem(host, cfg["network"]["base_delay_ms"] + extra_ms, jitter_ms)


def clear_delay(host, cfg):
    set_netem(host, cfg["network"]["base_delay_ms"])


# ---------------------------------------------------------------------------------- policy control
def set_policy(cfg, mode, wait_s=8.0):
    """Ask the controller to switch policy (writes the policy file) and wait for its acknowledgement."""
    pf, sf = project_path(cfg["controller"]["policy_file"]), project_path(cfg["controller"]["state_file"])
    os.makedirs(os.path.dirname(pf), exist_ok=True)
    tmp = pf + ".tmp"
    with open(tmp, "w") as fh:
        json.dump({"mode": mode, "ts": time.time()}, fh)
    os.replace(tmp, pf)
    end = time.time() + wait_s
    while time.time() < end:
        try:
            with open(sf) as fh:
                if json.load(fh).get("requested") == mode:
                    return True
        except (OSError, ValueError):
            pass
        time.sleep(0.2)
    info("*** WARNING: controller did not acknowledge policy '%s' within %.0fs (is it running?)\n" % (mode, wait_s))
    return False


# ---------------------------------------------------------------------------------- background traffic
def start_background(net, cfg, rate_mbps, duration=0, logfile=None):
    n = cfg["network"]
    cmd = ["python3", os.path.join(ROOT, "src", "traffic_gen.py"), "send", "--dst", n["server_ip"],
           "--port", str(n["background_port"]), "--rate-mbps", str(rate_mbps)]
    if duration:
        cmd += ["--duration", str(duration)]
    out = open(logfile, "a") if logfile else subprocess.DEVNULL
    return net.get("bg").popen(cmd, stdout=out, stderr=subprocess.STDOUT)


def start_sink(net, cfg, logfile=None):
    cmd = ["python3", os.path.join(ROOT, "src", "traffic_gen.py"), "sink", "--port",
           str(cfg["network"]["background_port"])]
    out = open(logfile, "a") if logfile else subprocess.DEVNULL
    return net.get("srv").popen(cmd, stdout=out, stderr=subprocess.STDOUT)


def start_server(net, cfg, logfile):
    cmd = ["python3", os.path.join(ROOT, "src", "time_server.py"), "--bind", "0.0.0.0",
           "--port", str(cfg["network"]["sync_port"]),
           "--clock-offset-ms", str(cfg["server"]["reference_offset_ms"]), "--log", logfile]
    return net.get("srv").popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def wait_for_controller(cfg, timeout=30):
    """Wait until the controller installed the table-miss flow on the switch."""
    end = time.time() + timeout
    while time.time() < end:
        r = _run(["ovs-ofctl", "-O", "OpenFlow13", "dump-flows", SW])
        if "CONTROLLER" in r.stdout.upper():
            return True
        time.sleep(0.5)
    return False


def dump_switch(path, label):
    """Save OVS flow/port/queue counters (evidence of rules + queue usage) to a text file."""
    with open(path, "a") as fh:
        fh.write("===== %s  (epoch %.3f) =====\n" % (label, time.time()))
        for args in (["dump-flows", SW], ["dump-ports", SW], ["queue-stats", SW]):
            r = _run(["ovs-ofctl", "-O", "OpenFlow13"] + args)
            fh.write("--- ovs-ofctl %s ---\n%s\n" % (" ".join(args), r.stdout))


# ---------------------------------------------------------------------------------- interactive CLI
class TimeSyncCLI(CLI):
    cfg = None
    _bg = None

    def do_policy(self, line):
        "policy none|priority|auto : ask the SDN controller to change the sync-traffic policy"
        mode = line.strip()
        if mode not in ("none", "priority", "auto"):
            print("usage: policy none|priority|auto")
            return
        print("acknowledged" if set_policy(self.cfg, mode) else "no acknowledgement from controller")

    def do_delay(self, line):
        "delay <host> <ms> : add egress delay (netem) on a host, e.g.  delay c1 50"
        p = line.split()
        if len(p) != 2:
            print("usage: delay <host> <ms>")
            return
        inject_delay(self.mn.get(p[0]), self.cfg, float(p[1]))

    def do_cleardelay(self, line):
        "cleardelay <host> : restore base delay on a host"
        clear_delay(self.mn.get(line.strip()), self.cfg)

    def do_congest(self, line):
        "congest <rate_mbps> [seconds] : start UDP background load  bg -> srv"
        p = line.split()
        rate = float(p[0]) if p else 20.0
        dur = float(p[1]) if len(p) > 1 else 0
        self.do_stopcongest("")
        self._bg = start_background(self.mn, self.cfg, rate, dur)
        print("background traffic started at %.1f Mbps" % rate)

    def do_stopcongest(self, _line):
        "stopcongest : stop the background load"
        if self._bg and self._bg.poll() is None:
            self._bg.terminate()
        self._bg = None

    def do_flows(self, _line):
        "flows : show OVS flow table and queue counters"
        for args in (["dump-flows", SW], ["queue-stats", SW]):
            print(_run(["ovs-ofctl", "-O", "OpenFlow13"] + args).stdout)


def main():
    if os.geteuid() != 0:
        sys.exit("Mininet needs root: sudo python3 topology/mininet_topology.py")
    cfg = load_config()
    setLogLevel("info")
    net = build_network(cfg)
    net.start()
    try:
        configure_qos(net, cfg)
        if not wait_for_controller(cfg):
            info("*** WARNING: no controller connection. Start it first: scripts/start_controller.sh\n")
        apply_base_delay(net, cfg)
        net.pingAll()
        sink = start_sink(net, cfg)
        TimeSyncCLI.cfg = cfg
        info("*** Start the server:   srv python3 src/time_server.py &\n"
             "*** Start a client:     c1 python3 src/time_client.py --id c1 --clock-offset-ms 800\n")
        TimeSyncCLI(net)
        sink.terminate()
    finally:
        net.stop()


if __name__ == "__main__":
    main()
