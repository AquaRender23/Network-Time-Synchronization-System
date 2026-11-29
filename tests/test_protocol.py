"""Unit tests for the UDP message protocol: round-trips and rejection of malformed input."""
import json
import unittest

import _path  # noqa: F401
from time_protocol import (MAX_DATAGRAM, MSG_REQ, MSG_RESP, ProtocolError, decode_message,
                           encode_request, encode_response)


class TestProtocol(unittest.TestCase):
    def test_request_roundtrip(self):
        m = decode_message(encode_request("c1", 42, 123456789))
        self.assertEqual((m["type"], m["client_id"], m["req_id"], m["t1"]), (MSG_REQ, "c1", 42, 123456789))

    def test_response_roundtrip(self):
        m = decode_message(encode_response("c2", 7, 1, 2, 3))
        self.assertEqual(m["type"], MSG_RESP)
        self.assertEqual((m["t1"], m["t2"], m["t3"]), (1, 2, 3))

    def _bad(self, data):
        with self.assertRaises(ProtocolError):
            decode_message(data)

    def test_garbage(self):
        self._bad(b"")
        self._bad(b"\xff\xfe\x00")
        self._bad(b"not json")
        self._bad(b"[1,2,3]")
        self._bad(b"null")

    def test_oversize(self):
        self._bad(b"{" + b" " * (MAX_DATAGRAM + 10) + b"}")

    def test_wrong_version_and_type(self):
        good = json.loads(encode_request("c1", 1, 1))
        for patch in ({"v": 2}, {"v": True}, {"type": "HELLO"}, {"type": None}):
            self._bad(json.dumps({**good, **patch}).encode())

    def test_missing_fields(self):
        good = json.loads(encode_response("c1", 1, 1, 2, 3))
        for f in ("client_id", "req_id", "t1", "t2", "t3"):
            d = dict(good)
            del d[f]
            self._bad(json.dumps(d).encode())

    def test_bad_types(self):
        good = json.loads(encode_request("c1", 1, 1))
        for patch in ({"t1": "5"}, {"t1": 1.5}, {"t1": -1}, {"t1": True}, {"req_id": None},
                      {"client_id": 5}, {"client_id": ""}, {"client_id": "bad id!"},
                      {"client_id": "x" * 100}, {"t1": 2 ** 70}):
            self._bad(json.dumps({**good, **patch}).encode())

    def test_t3_before_t2_rejected(self):
        self._bad(encode_response("c1", 1, 1, 10, 5))

    def test_non_bytes(self):
        with self.assertRaises(ProtocolError):
            decode_message("string")


if __name__ == "__main__":
    unittest.main()
