"""Integration tests: real UDP sockets on loopback (no Mininet needed).

They run the real TimeServer in a thread and real SyncClient objects against it, with known artificial
clock offsets as ground truth, and exercise loss, duplication, malformed and spoofed datagrams, outage
and recovery.
"""
import socket
import threading
import time
import unittest

import _path  # noqa: F401
from time_client import SyncClient
from time_protocol import encode_response
from time_server import TimeServer

MS = 1_000_000
SERVER_OFFSET_MS = 750


class ServerFixture:
    def __init__(self, **kw):
        self.server = TimeServer("127.0.0.1", 0, SERVER_OFFSET_MS * MS, **kw)
        self.addr = ("127.0.0.1", self.server.address[1])
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def stop(self):
        self.server.stop()
        self.thread.join(timeout=2)


def make_client(addr, cid="c1", offset_ms=-250, **kw):
    kw.setdefault("timeout_s", 0.3)
    kw.setdefault("max_retries", 2)
    return SyncClient(cid, addr, offset_ms * MS, truth_server_offset_ns=SERVER_OFFSET_MS * MS, **kw)


class TestUdpSync(unittest.TestCase):
    def test_single_client_known_offset(self):
        fx = ServerFixture()
        c = make_client(fx.addr)
        try:
            row = c.sync_round(0)
            self.assertEqual(row["status"], "ok")
            # true offset = 750 - (-250) = 1000 ms; loopback is symmetric so error is tiny
            self.assertAlmostEqual(row["offset_ms"], 1000.0, delta=5.0)
            self.assertLess(abs(row["logical_error_ms"]), 5.0)
            self.assertGreaterEqual(row["rtt_ms"], 0.0)
            # logical clock is corrected relative to the server's reference clock
            server_now = time.time_ns() + SERVER_OFFSET_MS * MS
            self.assertAlmostEqual((c.logical_time_ns() - server_now) / MS, 0.0, delta=5.0)
        finally:
            c.close()
            fx.stop()

    def test_multiple_clients_concurrent_different_offsets(self):
        fx = ServerFixture()
        offsets = {"c1": 0, "c2": 5000, "c3": -3000}
        results = {}

        def run(cid):
            cl = make_client(fx.addr, cid, offsets[cid])
            try:
                rows = [cl.sync_round(i) for i in range(5)]
                results[cid] = (rows, cl)
            finally:
                cl.close()

        try:
            ts = [threading.Thread(target=run, args=(c,)) for c in offsets]
            [t.start() for t in ts]
            [t.join(10) for t in ts]
            self.assertEqual(set(results), set(offsets))
            for cid, (rows, cl) in results.items():
                self.assertTrue(all(r["status"] == "ok" for r in rows), cid)
                true = SERVER_OFFSET_MS - offsets[cid]
                self.assertAlmostEqual(cl.sync.applied_offset_ns / MS, true, delta=5.0)
            self.assertEqual(fx.server.stats["answered"], 15)
        finally:
            fx.stop()

    def test_lost_requests_are_retried(self):
        fx = ServerFixture(drop_prob=0.5, seed=1)
        c = make_client(fx.addr, max_retries=8)
        try:
            rows = [c.sync_round(i) for i in range(10)]
            self.assertTrue(all(r["status"] == "ok" for r in rows))
            self.assertGreater(c.counters["attempts"], 10)      # retries happened
            self.assertGreater(c.counters["timeouts"], 0)
        finally:
            c.close()
            fx.stop()

    def test_duplicate_responses_ignored(self):
        fx = ServerFixture(dup_prob=1.0)
        c = make_client(fx.addr)
        try:
            rows = [c.sync_round(i) for i in range(4)]
            self.assertTrue(all(r["status"] == "ok" for r in rows))
            # every duplicate must have been discarded rather than double-counted
            self.assertGreaterEqual(sum(r["ignored_msgs"] for r in rows[1:]), 1)
            self.assertEqual(c.counters["ok_rounds"], 4)
        finally:
            c.close()
            fx.stop()

    def test_server_unavailable_then_recovers(self):
        # bind a socket to reserve a port, but never answer -> client must time out gracefully
        dead = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        dead.bind(("127.0.0.1", 0))
        addr = dead.getsockname()
        c = make_client(addr, timeout_s=0.1, max_retries=1)
        try:
            row = c.sync_round(0)
            self.assertIn(row["status"], ("timeout", "unreachable"))
            self.assertEqual(c.counters["attempts"], 2)         # 1 try + 1 retry: bounded
            self.assertFalse(c.sync.synchronised)
        finally:
            c.close()
            dead.close()
        # the server comes back on a new port: a fresh client synchronises normally
        fx = ServerFixture()
        c2 = make_client(fx.addr)
        try:
            self.assertEqual(c2.sync_round(0)["status"], "ok")
        finally:
            c2.close()
            fx.stop()

    def test_malformed_datagrams_do_not_crash_server(self):
        fx = ServerFixture()
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.3)
        c = make_client(fx.addr)
        try:
            for junk in (b"", b"garbage", b"\xff\x00", b'{"v":1,"type":"SYNC_REQ"}', b"[]", b"x" * 5000):
                s.sendto(junk, fx.addr)
            with self.assertRaises(socket.timeout):    # server must not answer garbage
                s.recvfrom(2048)
            self.assertEqual(c.sync_round(0)["status"], "ok")    # still alive
            self.assertGreaterEqual(fx.server.stats["malformed"], 5)
        finally:
            s.close()
            c.close()
            fx.stop()

    def test_spoofed_and_foreign_responses_ignored(self):
        """A response for another client / another req_id / from another source must not be accepted."""
        fx = ServerFixture(drop_prob=1.0)           # real server never answers; attacker does
        attacker = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        attacker.bind(("127.0.0.1", 0))
        c = make_client(fx.addr, timeout_s=0.4, max_retries=0)
        try:
            def inject():
                time.sleep(0.1)
                # wrong source port (not the server) - must be dropped by the source check
                attacker.sendto(encode_response("c1", c._req_counter, 1, 2, 3), c.sock.getsockname())
            threading.Thread(target=inject, daemon=True).start()
            row = c.sync_round(0)
            self.assertEqual(row["status"], "timeout")
            self.assertGreaterEqual(row["ignored_msgs"], 1)
            self.assertFalse(c.sync.synchronised)
        finally:
            attacker.close()
            c.close()
            fx.stop()

    def test_response_for_other_client_ignored(self):
        """Server-side echo of a different client_id must be rejected even from the right source."""
        srv_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        srv_sock.bind(("127.0.0.1", 0))
        addr = srv_sock.getsockname()
        c = make_client(addr, cid="c1", timeout_s=0.4, max_retries=0)

        def fake_server():
            data, src = srv_sock.recvfrom(2048)
            import json
            req = json.loads(data)
            now = time.time_ns()
            srv_sock.sendto(encode_response("c2", req["req_id"], req["t1"], now, now), src)   # wrong id
            srv_sock.sendto(encode_response("c1", req["req_id"] + 1, req["t1"], now, now), src)  # wrong req
            srv_sock.sendto(encode_response("c1", req["req_id"], req["t1"] + 1, now, now), src)  # wrong t1

        t = threading.Thread(target=fake_server, daemon=True)
        t.start()
        try:
            row = c.sync_round(0)
            self.assertEqual(row["status"], "timeout")
            self.assertEqual(row["ignored_msgs"], 3)
        finally:
            c.close()
            srv_sock.close()
            t.join(1)


if __name__ == "__main__":
    unittest.main()
