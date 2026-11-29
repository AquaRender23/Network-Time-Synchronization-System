"""Application-level UDP message protocol (JSON, one message per datagram).

Request  (client -> server):
    {"v":1, "type":"SYNC_REQ",  "client_id":"c1", "req_id":12345, "t1":<ns>}
Response (server -> client):
    {"v":1, "type":"SYNC_RESP", "client_id":"c1", "req_id":12345, "t1":<ns>, "t2":<ns>, "t3":<ns>}

All timestamps are integer nanoseconds since the Unix epoch, read from the *sender's own*
wall clock (plus that host's configured artificial offset). The server echoes client_id,
req_id and t1 so the client can match a response to exactly one outstanding request.
"""
import json
import re

PROTOCOL_VERSION = 1
MSG_REQ = "SYNC_REQ"
MSG_RESP = "SYNC_RESP"
MAX_DATAGRAM = 1024
_CLIENT_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_MAX_TS = 2 ** 63 - 1


class ProtocolError(ValueError):
    """Raised for any malformed or invalid datagram."""


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _encode(obj):
    return json.dumps(obj, separators=(",", ":")).encode("utf-8")


def encode_request(client_id, req_id, t1):
    return _encode({"v": PROTOCOL_VERSION, "type": MSG_REQ, "client_id": client_id,
                    "req_id": req_id, "t1": t1})


def encode_response(client_id, req_id, t1, t2, t3):
    return _encode({"v": PROTOCOL_VERSION, "type": MSG_RESP, "client_id": client_id,
                    "req_id": req_id, "t1": t1, "t2": t2, "t3": t3})


_REQUIRED = {
    MSG_REQ: ("client_id", "req_id", "t1"),
    MSG_RESP: ("client_id", "req_id", "t1", "t2", "t3"),
}


def decode_message(data):
    """Parse and validate a datagram. Returns a dict or raises ProtocolError."""
    if not isinstance(data, (bytes, bytearray)):
        raise ProtocolError("datagram must be bytes")
    if len(data) == 0:
        raise ProtocolError("empty datagram")
    if len(data) > MAX_DATAGRAM:
        raise ProtocolError("datagram too large (%d bytes)" % len(data))
    try:
        msg = json.loads(bytes(data).decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ProtocolError("not valid UTF-8 JSON: %s" % exc)
    if not isinstance(msg, dict):
        raise ProtocolError("top-level JSON value must be an object")
    if msg.get("v") != PROTOCOL_VERSION or isinstance(msg.get("v"), bool):
        raise ProtocolError("unsupported protocol version: %r" % (msg.get("v"),))
    mtype = msg.get("type")
    if mtype not in _REQUIRED:
        raise ProtocolError("unknown message type: %r" % (mtype,))
    for field in _REQUIRED[mtype]:
        if field not in msg:
            raise ProtocolError("missing field: %s" % field)
    cid = msg["client_id"]
    if not isinstance(cid, str) or not _CLIENT_ID_RE.match(cid):
        raise ProtocolError("invalid client_id")
    for field in _REQUIRED[mtype]:
        if field == "client_id":
            continue
        val = msg[field]
        if not _is_int(val) or val < 0 or val > _MAX_TS:
            raise ProtocolError("field %s must be a non-negative integer" % field)
    if mtype == MSG_RESP and msg["t3"] < msg["t2"]:
        raise ProtocolError("t3 < t2 (server send time before receive time)")
    return msg
