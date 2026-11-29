#!/usr/bin/env python3
"""Reference time server: answers UDP SYNC_REQ datagrams with T2/T3 timestamps.

It serves any number of clients from one UDP socket (each datagram is independent, so no per-client
state is required). Its clock = real wall clock + --clock-offset-ms, so tests have a known ground
truth without touching the operating-system clock.

--drop-prob / --dup-prob are FAULT-INJECTION options for tests only (default 0).
"""
import argparse
import os
import random
import signal
import socket
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from clock_sync import OffsetClock  # noqa: E402
from config import load_config, project_path  # noqa: E402
from logger_config import setup_logging  # noqa: E402
from time_protocol import (MAX_DATAGRAM, MSG_REQ, MSG_RESP, ProtocolError,  # noqa: E402
                           decode_message, encode_response)


class TimeServer:
    def __init__(self, host="0.0.0.0", port=5005, clock_offset_ns=0, drop_prob=0.0,
                 dup_prob=0.0, logger=None, seed=None):
        self.clock = OffsetClock(clock_offset_ns)
        self.log = logger or setup_logging("time_server", console=False)
        self.drop_prob = drop_prob
        self.dup_prob = dup_prob
        self._rng = random.Random(seed)
        self._stop = threading.Event()
        self.stats = {"received": 0, "answered": 0, "malformed": 0, "dropped_test": 0,
                      "duplicated_test": 0, "ignored_type": 0}
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind((host, port))
        self.sock.settimeout(0.2)  # lets the loop notice stop() promptly

    @property
    def address(self):
        return self.sock.getsockname()

    def stop(self):
        self._stop.set()

    def serve_forever(self):
        self.log.info("time server listening on %s:%d (reference offset %+.3f ms)",
                      self.address[0], self.address[1], self.clock.offset_ns / 1e6)
        try:
            while not self._stop.is_set():
                try:
                    data, addr = self.sock.recvfrom(MAX_DATAGRAM * 2)
                except socket.timeout:
                    continue
                except OSError as exc:
                    if self._stop.is_set():
                        break
                    self.log.error("recvfrom failed: %s", exc)
                    continue
                t2 = self.clock.now_ns()  # stamp as early as possible after receive
                self._handle(data, addr, t2)
        finally:
            self.sock.close()
            self.log.info("time server stopped; stats=%s", self.stats)

    def _handle(self, data, addr, t2):
        self.stats["received"] += 1
        try:
            msg = decode_message(data)
        except ProtocolError as exc:
            self.stats["malformed"] += 1
            self.log.warning("malformed datagram from %s:%d dropped: %s", addr[0], addr[1], exc)
            return  # never answer garbage (avoids reflection/amplification)
        if msg["type"] != MSG_REQ:
            self.stats["ignored_type"] += 1
            self.log.warning("ignoring %s from %s:%d", msg["type"], addr[0], addr[1])
            return
        if self.drop_prob and self._rng.random() < self.drop_prob:
            self.stats["dropped_test"] += 1
            self.log.info("TEST-DROP request %s/%d from %s", msg["client_id"], msg["req_id"], addr[0])
            return
        t3 = self.clock.now_ns()  # stamp right before sending
        reply = encode_response(msg["client_id"], msg["req_id"], msg["t1"], t2, t3)
        try:
            self.sock.sendto(reply, addr)
            if self.dup_prob and self._rng.random() < self.dup_prob:
                self.sock.sendto(reply, addr)
                self.stats["duplicated_test"] += 1
        except OSError as exc:
            self.log.error("sendto %s failed: %s", addr, exc)
            return
        self.stats["answered"] += 1
        self.log.info("req %s/%d from %s:%d t1=%d t2=%d t3=%d -> %s", msg["client_id"], msg["req_id"],
                      addr[0], addr[1], msg["t1"], t2, t3, MSG_RESP)


def main():
    cfg = load_config()
    ap = argparse.ArgumentParser(description="UDP reference time server")
    ap.add_argument("--bind", default=cfg["server"]["bind"])
    ap.add_argument("--port", type=int, default=cfg["network"]["sync_port"])
    ap.add_argument("--clock-offset-ms", type=float, default=cfg["server"]["reference_offset_ms"],
                    help="artificial offset of the reference clock (ms); OS clock is never changed")
    ap.add_argument("--log", default=cfg["server"]["log_file"])
    ap.add_argument("--log-level", default="INFO")
    ap.add_argument("--drop-prob", type=float, default=0.0, help="TEST ONLY: drop requests")
    ap.add_argument("--dup-prob", type=float, default=0.0, help="TEST ONLY: duplicate responses")
    a = ap.parse_args()
    log = setup_logging("time_server", project_path(a.log) if a.log else None, a.log_level)
    srv = TimeServer(a.bind, a.port, int(a.clock_offset_ms * 1e6), a.drop_prob, a.dup_prob, log)
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: srv.stop())
    srv.serve_forever()


if __name__ == "__main__":
    main()
