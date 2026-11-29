#!/usr/bin/env python3
"""Background UDP load generator and sink (no iperf dependency).

  send:  python3 src/traffic_gen.py send --dst 10.0.0.1 --port 6000 --rate-mbps 20 --duration 15
  sink:  python3 src/traffic_gen.py sink --port 6000

The sender paces packets to the requested offered rate (a rate above the bottleneck link creates
congestion). The sink just counts what arrives.
"""
import argparse
import signal
import socket
import sys
import time

PAYLOAD = 1200


def run_send(dst, port, rate_mbps, duration, stop):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1 << 20)
    payload = b"\0" * PAYLOAD
    bytes_per_s = rate_mbps * 1e6 / 8.0
    t0 = time.monotonic()
    sent_bytes = sent_pkts = 0
    try:
        while not stop["flag"]:
            elapsed = time.monotonic() - t0
            if duration and elapsed >= duration:
                break
            # send everything that is "due" at the target rate, then sleep a little
            while sent_bytes < bytes_per_s * elapsed and not stop["flag"]:
                try:
                    sock.sendto(payload, (dst, port))
                except (BlockingIOError, OSError):
                    break
                sent_bytes += PAYLOAD
                sent_pkts += 1
            time.sleep(0.002)
    finally:
        sock.close()
        dt = max(time.monotonic() - t0, 1e-9)
        print("sender done: %d pkts, %.2f Mbps offered over %.1fs" % (sent_pkts, sent_bytes * 8 / dt / 1e6, dt),
              flush=True)


def run_sink(port, stop):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 << 20)
    sock.bind(("0.0.0.0", port))
    sock.settimeout(0.5)
    n = b = 0
    t0 = time.monotonic()
    while not stop["flag"]:
        try:
            data, _ = sock.recvfrom(4096)
            n += 1
            b += len(data)
        except socket.timeout:
            continue
    dt = max(time.monotonic() - t0, 1e-9)
    print("sink done: %d pkts, %.2f Mbps average over %.1fs" % (n, b * 8 / dt / 1e6, dt), flush=True)


def main():
    ap = argparse.ArgumentParser(description="UDP background traffic")
    sub = ap.add_subparsers(dest="mode", required=True)
    s = sub.add_parser("send")
    s.add_argument("--dst", required=True)
    s.add_argument("--port", type=int, default=6000)
    s.add_argument("--rate-mbps", type=float, default=20.0)
    s.add_argument("--duration", type=float, default=0, help="seconds (0 = until killed)")
    k = sub.add_parser("sink")
    k.add_argument("--port", type=int, default=6000)
    a = ap.parse_args()
    stop = {"flag": False}
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.__setitem__("flag", True))
    if a.mode == "send":
        run_send(a.dst, a.port, a.rate_mbps, a.duration, stop)
    else:
        run_sink(a.port, stop)
    return 0


if __name__ == "__main__":
    sys.exit(main())
