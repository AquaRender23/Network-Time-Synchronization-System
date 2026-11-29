"""Ryu (OpenFlow 1.3) controller for the Network Time Synchronisation project.

What it does
  1. L2 learning switch  - installs eth_dst forwarding flows (priority 10) so hosts can talk.
  2. Classifies UDP traffic - installs higher-priority (100/90) flows that match
        UDP dst port == sync_port  (sync requests to the server)
        UDP src port == sync_port  (sync responses to clients)
        UDP dst port == background_port (background load, for counters)
     In mode "priority" the sync flows carry  set_queue(1) + output  so the packets really are
     placed in the high-priority OVS (linux-htb) queue configured by topology/mininet_topology.py.
     In mode "none" the same flows only count and forward (queue 0 = default, best effort).
  3. Dynamic policy   - mode comes from a small JSON file (manual: none | priority) or "auto":
     the controller measures port utilisation from OpenFlow port statistics and switches between
     the two modes by itself (see policy.AutoPolicy). Every change is logged and written to
     policy_events.csv together with the last flow counters (before/after evidence).
  4. Monitoring       - polls flow, port and queue statistics every stats_interval_s into flow_stats.csv.

Honest note: an OpenFlow flow rule alone gives NO bandwidth guarantee. The guarantee/priority comes
from the OVS QoS queues (min-rate / priority) that the topology script configures; the flow rule only
steers packets into the queue.

Run:  ryu-manager --ofp-tcp-listen-port 6653 sdn/controller.py     (or osken-manager)
"""
import csv
import json
import logging
import os
import sys
import time
from importlib import import_module

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:                                   # Ryu is preferred; os-ken is its maintained fork (same API)
    import ryu as _fw
    _FW = "ryu"
except ImportError:                    # pragma: no cover
    import os_ken as _fw
    _FW = "os_ken"


def _imp(name):
    return import_module("%s.%s" % (_FW, name))


app_manager = _imp("base.app_manager")
handler = _imp("controller.handler")
ofp_event = _imp("controller.ofp_event")
ofproto_v1_3 = _imp("ofproto.ofproto_v1_3")
packet = _imp("lib.packet.packet")
ethernet = _imp("lib.packet.ethernet")
ether_types = _imp("lib.packet.ether_types")
arp_lib = _imp("lib.packet.arp")
ipv4_lib = _imp("lib.packet.ipv4")
hub = _imp("lib.hub")

from config import load_config, project_path  # noqa: E402
from policy import VALID_REQUESTED, AutoPolicy  # noqa: E402

COOKIE_SYNC = 0x5A01
COOKIE_BG = 0x5A02
PRIO_TABLE_MISS, PRIO_L2, PRIO_BG, PRIO_SYNC = 0, 10, 90, 100
SYNC_QUEUE = 1
STATS_FIELDS = ["ts_epoch", "kind", "dpid", "name", "packets", "bytes", "rate_bps", "mode"]
EVENT_FIELDS = ["ts_epoch", "from_mode", "to_mode", "requested", "reason", "sync_pkts", "sync_bytes",
                "bg_pkts", "bg_bytes", "max_port_util"]


class _Csv:
    def __init__(self, path, fields):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        new = not os.path.exists(path) or os.path.getsize(path) == 0
        self.fh = open(path, "a", newline="")
        self.w = csv.DictWriter(self.fh, fieldnames=fields, extrasaction="ignore")
        if new:
            self.w.writeheader()
            self.fh.flush()

    def write(self, row):
        self.w.writerow(row)
        self.fh.flush()


class TimeSyncController(app_manager.OSKenApp if _FW == "os_ken" else app_manager.RyuApp):
    OFP_VERSIONS = [ofproto_v1_3.OFP_VERSION]

    def __init__(self, *args, **kwargs):
        super(TimeSyncController, self).__init__(*args, **kwargs)
        cfg = load_config()
        net, ctl = cfg["network"], cfg["controller"]
        self.sync_port = net["sync_port"]
        self.bg_port = net["background_port"]
        self.capacity_bps = net["link_bandwidth_mbps"] * 1e6
        self.interval = float(ctl["stats_interval_s"])
        self.policy_file = project_path(ctl["policy_file"])
        self.state_file = project_path(ctl["state_file"])
        self.stats_csv = _Csv(project_path(ctl["stats_csv"]), STATS_FIELDS)
        self.events_csv = _Csv(project_path(ctl["policy_events_csv"]), EVENT_FIELDS)
        a = ctl["auto"]
        self.auto = AutoPolicy(a["high_utilization"], a["low_utilization"],
                               a["hold_up_intervals"], a["hold_down_intervals"])
        self.requested = ctl.get("default_policy", "none")
        self.effective = "none" if self.requested != "priority" else "priority"
        self.datapaths = {}
        self.mac_to_port = {}            # dpid -> {mac: port}
        self.prev = {}                   # (kind, dpid, key) -> (bytes, ts) for rate computation
        self.last_totals = {"sync": (0, 0), "bg": (0, 0)}
        self.last_util = 0.0
        self.logger.setLevel(logging.INFO)
        os.makedirs(os.path.dirname(self.policy_file), exist_ok=True)
        self._write_state()
        hub.spawn(self._policy_loop)
        hub.spawn(self._stats_loop)
        self.logger.info("controller up (%s): sync UDP port %d, bg port %d, capacity %.0f Mbps, "
                         "default policy %s", _FW, self.sync_port, self.bg_port,
                         self.capacity_bps / 1e6, self.requested)

    # ------------------------------------------------------------------ switch handshake
    @handler.set_ev_cls(ofp_event.EventOFPSwitchFeatures, handler.CONFIG_DISPATCHER)
    def _features(self, ev):
        dp = ev.msg.datapath
        ofp, parser = dp.ofproto, dp.ofproto_parser
        self.datapaths[dp.id] = dp
        self.mac_to_port.setdefault(dp.id, {})
        # table-miss: send the whole packet to the controller (no buffering -> simple packet-out)
        match = parser.OFPMatch()
        actions = [parser.OFPActionOutput(ofp.OFPP_CONTROLLER, ofp.OFPCML_NO_BUFFER)]
        self._add_flow(dp, PRIO_TABLE_MISS, match, actions)
        self.logger.info("switch %s connected; table-miss installed", dp.id)

    @handler.set_ev_cls(ofp_event.EventOFPStateChange, [handler.MAIN_DISPATCHER, handler.DEAD_DISPATCHER])
    def _state_change(self, ev):
        dp = ev.datapath
        if ev.state == handler.MAIN_DISPATCHER:
            self.datapaths[dp.id] = dp
        elif dp.id in self.datapaths:
            del self.datapaths[dp.id]
            self.logger.warning("switch %s disconnected", dp.id)

    # ------------------------------------------------------------------ flow helpers
    def _add_flow(self, dp, priority, match, actions, cookie=0):
        parser, ofp = dp.ofproto_parser, dp.ofproto
        inst = [parser.OFPInstructionActions(ofp.OFPIT_APPLY_ACTIONS, actions)]
        dp.send_msg(parser.OFPFlowMod(datapath=dp, cookie=cookie, command=ofp.OFPFC_ADD,
                                      priority=priority, match=match, instructions=inst))

    def _delete_flows(self, dp, cookie):
        parser, ofp = dp.ofproto_parser, dp.ofproto
        dp.send_msg(parser.OFPFlowMod(datapath=dp, cookie=cookie, cookie_mask=0xFFFFFFFFFFFFFFFF,
                                      table_id=ofp.OFPTT_ALL, command=ofp.OFPFC_DELETE,
                                      out_port=ofp.OFPP_ANY, out_group=ofp.OFPG_ANY,
                                      match=parser.OFPMatch()))

    def _install_class_flows(self, dp, mac, port):
        """Classification flows towards `mac`: sync requests, sync responses, background."""
        parser = dp.ofproto_parser
        queue_actions = ([parser.OFPActionSetQueue(SYNC_QUEUE)] if self.effective == "priority" else [])
        out = [parser.OFPActionOutput(port)]
        base = dict(eth_type=0x0800, ip_proto=17, eth_dst=mac)
        self._add_flow(dp, PRIO_SYNC, parser.OFPMatch(udp_dst=self.sync_port, **base),
                       queue_actions + out, COOKIE_SYNC)
        self._add_flow(dp, PRIO_SYNC, parser.OFPMatch(udp_src=self.sync_port, **base),
                       queue_actions + out, COOKIE_SYNC)
        self._add_flow(dp, PRIO_BG, parser.OFPMatch(udp_dst=self.bg_port, **base), out, COOKIE_BG)

    # ------------------------------------------------------------------ learning switch
    @handler.set_ev_cls(ofp_event.EventOFPPacketIn, handler.MAIN_DISPATCHER)
    def _packet_in(self, ev):
        msg = ev.msg
        dp = msg.datapath
        ofp, parser = dp.ofproto, dp.ofproto_parser
        in_port = msg.match["in_port"]
        pkt = packet.Packet(msg.data)
        eth = pkt.get_protocols(ethernet.ethernet)[0]
        if eth.ethertype == ether_types.ETH_TYPE_LLDP:
            return
        table = self.mac_to_port.setdefault(dp.id, {})
        if eth.src not in table or table[eth.src] != in_port:
            table[eth.src] = in_port
            self._install_class_flows(dp, eth.src, in_port)
            self._add_flow(dp, PRIO_L2, parser.OFPMatch(eth_dst=eth.src), [parser.OFPActionOutput(in_port)])
            self.logger.info("learned %s on port %d (installed L2 + classification flows)", eth.src, in_port)
        out_port = table.get(eth.dst, ofp.OFPP_FLOOD)
        dp.send_msg(parser.OFPPacketOut(datapath=dp, buffer_id=ofp.OFP_NO_BUFFER, in_port=in_port,
                                        actions=[parser.OFPActionOutput(out_port)], data=msg.data))

    # ------------------------------------------------------------------ dynamic policy
    def _write_state(self):
        tmp = self.state_file + ".tmp"
        with open(tmp, "w") as fh:
            json.dump({"requested": self.requested, "effective": self.effective, "ts": time.time()}, fh)
        os.replace(tmp, self.state_file)

    def _apply_effective(self, new_mode, reason):
        """Re-install the classification flows for `new_mode` on every known switch/host."""
        old = self.effective
        if new_mode == old:
            return
        self.effective = new_mode
        for dpid, dp in list(self.datapaths.items()):
            for mac, port in self.mac_to_port.get(dpid, {}).items():
                self._install_class_flows(dp, mac, port)
        s, b = self.last_totals["sync"], self.last_totals["bg"]
        self.events_csv.write({"ts_epoch": time.time(), "from_mode": old, "to_mode": new_mode,
                               "requested": self.requested, "reason": reason, "sync_pkts": s[0],
                               "sync_bytes": s[1], "bg_pkts": b[0], "bg_bytes": b[1],
                               "max_port_util": round(self.last_util, 3)})
        self.logger.warning("POLICY CHANGE %s -> %s (%s); counters before change: sync=%d pkts/%d B, "
                            "background=%d pkts/%d B, max port util=%.2f",
                            old, new_mode, reason, s[0], s[1], b[0], b[1], self.last_util)
        self._write_state()

    def _policy_loop(self):
        last = None
        while True:
            hub.sleep(0.5)
            try:
                with open(self.policy_file) as fh:
                    want = json.load(fh).get("mode")
            except (OSError, ValueError):
                continue
            if want == last or want not in VALID_REQUESTED:
                continue
            last = want
            self.requested = want
            self.auto.reset()
            self.logger.info("policy request: %s", want)
            if want in ("none", "priority"):
                self._apply_effective(want, "manual request")
            self._write_state()          # ack for the experiment runner (requested field)

    # ------------------------------------------------------------------ statistics
    def _stats_loop(self):
        while True:
            hub.sleep(self.interval)
            for dp in list(self.datapaths.values()):
                p = dp.ofproto_parser
                ofp = dp.ofproto
                dp.send_msg(p.OFPFlowStatsRequest(dp))
                dp.send_msg(p.OFPPortStatsRequest(dp, 0, ofp.OFPP_ANY))
                dp.send_msg(p.OFPQueueStatsRequest(dp, 0, ofp.OFPP_ANY, ofp.OFPQ_ALL))

    def _rate(self, kind, dpid, key, nbytes, now):
        prev = self.prev.get((kind, dpid, key))
        self.prev[(kind, dpid, key)] = (nbytes, now)
        if not prev or now <= prev[1]:
            return 0.0
        return max(0.0, (nbytes - prev[0]) * 8.0 / (now - prev[1]))

    def _row(self, kind, dpid, name, pkts, nbytes, rate):
        self.stats_csv.write({"ts_epoch": time.time(), "kind": kind, "dpid": dpid, "name": name,
                              "packets": pkts, "bytes": nbytes, "rate_bps": round(rate, 1),
                              "mode": self.effective})

    @handler.set_ev_cls(ofp_event.EventOFPFlowStatsReply, handler.MAIN_DISPATCHER)
    def _flow_stats(self, ev):
        dpid, now = ev.msg.datapath.id, time.time()
        tot = {COOKIE_SYNC: [0, 0], COOKIE_BG: [0, 0]}
        for st in ev.msg.body:
            if st.cookie in tot:
                tot[st.cookie][0] += st.packet_count
                tot[st.cookie][1] += st.byte_count
        for cookie, name in ((COOKIE_SYNC, "sync"), (COOKIE_BG, "background")):
            pk, by = tot[cookie]
            self.last_totals["sync" if cookie == COOKIE_SYNC else "bg"] = (pk, by)
            self._row("flow", dpid, name, pk, by, self._rate("flow", dpid, name, by, now))

    @handler.set_ev_cls(ofp_event.EventOFPPortStatsReply, handler.MAIN_DISPATCHER)
    def _port_stats(self, ev):
        dp = ev.msg.datapath
        now = time.time()
        max_rate = 0.0
        for st in ev.msg.body:
            if st.port_no >= 0xFFFFFF00:          # skip OFPP_LOCAL etc.
                continue
            rate = self._rate("port", dp.id, st.port_no, st.tx_bytes, now)
            max_rate = max(max_rate, rate)
            self._row("port_tx", dp.id, "port%d" % st.port_no, st.tx_packets, st.tx_bytes, rate)
        self.last_util = max_rate / self.capacity_bps
        if self.requested == "auto":
            new = self.auto.update(self.last_util, self.effective)
            if new:
                self._apply_effective(new, "auto: max port utilisation %.2f" % self.last_util)

    @handler.set_ev_cls(ofp_event.EventOFPQueueStatsReply, handler.MAIN_DISPATCHER)
    def _queue_stats(self, ev):
        dp, now = ev.msg.datapath, time.time()
        for st in ev.msg.body:
            key = "p%d_q%d" % (st.port_no, st.queue_id)
            self._row("queue_tx", dp.id, key, st.tx_packets, st.tx_bytes,
                      self._rate("queue", dp.id, key, st.tx_bytes, now))
