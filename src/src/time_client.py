#!/usr/bin/env python3
"""UDP time-synchronisation client.

Periodically runs a synchronisation round against the reference server, computes RTT and offset
(clock_sync.compute_rtt_offset), maintains a logical clock (the OS clock is never modified), and
writes one CSV row per request attempt.

Ground truth: if --truth-server-offset-ms is given, the client can compute its true error. All Mininet
hosts share one kernel clock, so true offset (server - client) = server_artificial - client_artificial,
which the experiment runner passes in. This is for EVALUATION only; the sync algorithm never reads it.
"""
import argparse
import os
import random
import signal
import socket
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from clock_sync import ClockSync, OffsetClock, compute_rtt_offset  # noqa: E402
from config import load_config, project_path  # noqa: E402
from logger_config import setup_logging  # noqa: E402
from metrics import CLIENT_FIELDS, CsvSink  # noqa: E402
from time_protocol import (MSG_RESP, ProtocolError, decode_message,  # noqa: E402
                           encode_request)

NS = 1e6  # ns per ms


class SyncClient:
    def __init__(self, client_id, server_addr, clock_offset_ns=0, timeout_s=1.0, max_retries=2,
                 filter_window=8, truth_server_offset_ns=None, sink=None, scenario="",
                 logger=None, local_ip=None):
        self.client_id = client_id
        self.server_addr = server_addr
        self.clock = OffsetClock(clock_offset_ns)
        self.sync = ClockSync(filter_window)
        self.timeout_s = timeout_s
        self.max_retries = max_retries
        self.truth_ns = (None if truth_server_offset_ns is None
                         else truth_server_offset_ns - clock_offset_ns)  # true (server - client)
        self.sink = sink
        self.scenario = scenario
        self.log = logger or setup_logging("time_client." + client_id, console=False)
        self._req_counter = random.SystemRandom().randrange(1, 2 ** 31)  # per-run random start
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        if local_ip:
            self.sock.bind((local_ip, 0))
        self.counters = {"rounds": 0, "ok_rounds": 0, "attempts": 0, "timeouts": 0}

    def close(self):
        self.sock.close()

    def logical_time_ns(self):
        """The corrected clock: wall + artificial offset + applied sync offset."""
        return self.sync.logical_time_ns(self.clock.now_ns())

    # ------------------------------------------------------------------ one attempt
    def _attempt(self, round_id, attempt_no):
        self._req_counter += 1
        req_id = self._req_counter
        row = {"ts_epoch": time.time(), "scenario": self.scenario, "client_id": self.client_id,
               "round": round_id, "attempt": attempt_no, "req_id": req_id, "status": "timeout",
               "ignored_msgs": 0}
        self.counters["attempts"] += 1
        t1 = self.clock.now_ns()
        m1 = time.monotonic_ns()
        try:
            self.sock.sendto(encode_request(self.client_id, req_id, t1), self.server_addr)
        except OSError as exc:  # e.g. network unreachable
            row["status"] = "unreachable"
            self.log.warning("send failed (%s)", exc)
            time.sleep(self.timeout_s)
            return row, None
        deadline = m1 + int(self.timeout_s * 1e9)  # monotonic deadline: immune to clock steps
        ignored = 0
        while True:
            remaining = (deadline - time.monotonic_ns()) / 1e9
            if remaining <= 0:
                break
            self.sock.settimeout(remaining)
            try:
                data, src = self.sock.recvfrom(2048)
            except socket.timeout:
                break
            except ConnectionRefusedError:  # ICMP port-unreachable surfaced by the kernel
                row["status"] = "unreachable"
                time.sleep(max(0.0, (deadline - time.monotonic_ns()) / 1e9))
                break
            except OSError as exc:
                self.log.warning("recv error: %s", exc)
                break
            t4 = self.clock.now_ns()  # stamp immediately after receive
            m4 = time.monotonic_ns()
            if src != self.server_addr:
                ignored += 1
                self.log.warning("datagram from unexpected source %s ignored", src)
                continue
            try:
                msg = decode_message(data)
            except ProtocolError as exc:
                ignored += 1
                self.log.warning("malformed response ignored: %s", exc)
                continue
            # Match strictly: type, client id, request id and echoed t1 must all agree. Anything else
            # is a duplicate, a late reply to an earlier attempt, or another client's data.
            if (msg["type"] != MSG_RESP or msg["client_id"] != self.client_id
                    or msg["req_id"] != req_id or msg["t1"] != t1):
                ignored += 1
                self.log.info("ignoring stale/duplicate/foreign response req_id=%s (want %s)",
                              msg.get("req_id"), req_id)
                continue
            rtt_ns, off_ns = compute_rtt_offset(t1, msg["t2"], msg["t3"], t4)
            if rtt_ns < 0:
                ignored += 1
                self.log.warning("negative RTT (%d ns) - sample rejected", rtt_ns)
                continue
            self.sync.add_sample(rtt_ns, off_ns)
            row.update(status="ok", rtt_ms=rtt_ns / NS, offset_ms=off_ns / NS,
                       mono_rtt_ms=((m4 - m1) - (msg["t3"] - msg["t2"])) / NS,
                       applied_offset_ms=self.sync.applied_offset_ns / NS)
            if self.truth_ns is not None:
                row["raw_error_ms"] = (off_ns - self.truth_ns) / NS
                row["logical_error_ms"] = (self.sync.applied_offset_ns - self.truth_ns) / NS
            row["ignored_msgs"] = ignored
            return row, rtt_ns
        row["ignored_msgs"] = ignored
        self.counters["timeouts"] += 1
        return row, None

    # ------------------------------------------------------------------ one round
    def sync_round(self, round_id):
        """One synchronisation round: first attempt plus up to max_retries retries."""
        self.counters["rounds"] += 1
        last = None
        for attempt in range(self.max_retries + 1):
            row, rtt = self._attempt(round_id, attempt)
            if self.sink:
                self.sink.write(row)
            last = row
            if row["status"] == "ok":
                self.counters["ok_rounds"] += 1
                self.log.info("round %d ok: rtt=%.3f ms offset=%+.3f ms applied=%+.3f ms",
                              round_id, row["rtt_ms"], row["offset_ms"], row["applied_offset_ms"])
                return row
            self.log.warning("round %d attempt %d failed (%s)", round_id, attempt, row["status"])
        return last


def format_status(cid, row, counters):
    if row["status"] == "ok":
        err = row.get("logical_error_ms")
        errs = "%+8.3f" % err if err is not None else "     n/a"
        return ("[%s] OK  rtt=%8.3f ms  offset=%+11.3f ms  applied=%+11.3f ms  err=%s ms  "
                "ok/rounds=%d/%d" % (cid, row["rtt_ms"], row["offset_ms"], row["applied_offset_ms"],
                                     errs, counters["ok_rounds"], counters["rounds"]))
    return "[%s] %s (attempt %d)  ok/rounds=%d/%d" % (cid, row["status"].upper(), row["attempt"],
                                                       counters["ok_rounds"], counters["rounds"])


def main():
    cfg = load_config()
    ap = argparse.ArgumentParser(description="UDP time-sync client")
    ap.add_argument("--id", required=True, help="client id, e.g. c1")
    ap.add_argument("--server", default=cfg["network"]["server_ip"])
    ap.add_argument("--port", type=int, default=cfg["network"]["sync_port"])
    ap.add_argument("--interval", type=float, default=cfg["client"]["interval_s"])
    ap.add_argument("--timeout", type=float, default=cfg["client"]["timeout_s"])
    ap.add_argument("--retries", type=int, default=cfg["client"]["max_retries"])
    ap.add_argument("--filter-window", type=int, default=cfg["client"]["filter_window"])
    ap.add_argument("--clock-offset-ms", type=float, default=0.0,
                    help="artificial offset of THIS client's clock (ms)")
    ap.add_argument("--truth-server-offset-ms", type=float, default=cfg["server"]["reference_offset_ms"],
                    help="server's artificial offset, used only to compute ground-truth error")
    ap.add_argument("--no-truth", action="store_true", help="do not compute ground-truth error")
    ap.add_argument("--duration", type=float, default=0, help="seconds to run (0 = until Ctrl-C)")
    ap.add_argument("--rounds", type=int, default=0, help="stop after N rounds (0 = unlimited)")
    ap.add_argument("--csv", default=None)
    ap.add_argument("--tag", default="", help="scenario label stored in the CSV")
    ap.add_argument("--log", default=None)
    ap.add_argument("--quiet", action="store_true", help="no per-round console line")
    a = ap.parse_args()

    log = setup_logging("time_client." + a.id, project_path(a.log) if a.log else None, "INFO",
                        console=False)
    csv_path = project_path(a.csv) if a.csv else project_path("results/client_%s.csv" % a.id)
    sink = CsvSink(csv_path, CLIENT_FIELDS)
    truth = None if a.no_truth else int(a.truth_server_offset_ms * 1e6)
    client = SyncClient(a.id, (a.server, a.port), int(a.clock_offset_ms * 1e6), a.timeout, a.retries,
                        a.filter_window, truth, sink, a.tag, log)
    stop = {"flag": False}
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.__setitem__("flag", True))

    start = time.monotonic()
    round_id = 0
    try:
        while not stop["flag"]:
            if a.duration and time.monotonic() - start >= a.duration:
                break
            if a.rounds and round_id >= a.rounds:
                break
            t0 = time.monotonic()
            row = client.sync_round(round_id)
            round_id += 1
            if not a.quiet:
                print(format_status(a.id, row, client.counters), flush=True)
            sleep_for = a.interval - (time.monotonic() - t0)
            end = time.monotonic() + max(0.0, sleep_for)
            while not stop["flag"] and time.monotonic() < end:
                time.sleep(min(0.05, max(0.0, end - time.monotonic())))
    finally:
        client.close()
        sink.close()
        c = client.counters
        print("[%s] finished: rounds=%d ok_rounds=%d attempts=%d timeouts=%d csv=%s"
              % (a.id, c["rounds"], c["ok_rounds"], c["attempts"], c["timeouts"], csv_path), flush=True)


if __name__ == "__main__":
    main()
