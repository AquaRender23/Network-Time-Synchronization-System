"""NTP-inspired four-timestamp clock synchronisation maths and logical clocks.

Timestamps (all integer nanoseconds, each read from the clock of the host that records it):
    T1 client send time          (client clock)
    T2 server receive time       (server clock)
    T3 server send time          (server clock)
    T4 client receive time       (client clock)

    RTT    = (T4 - T1) - (T3 - T2)
    Offset = ((T2 - T1) + (T3 - T4)) / 2

Sign convention: Offset = (server clock) - (client clock). A POSITIVE offset means the server is
AHEAD of the client, so the client's logical time is:  logical = local_wall + applied_offset.

Derivation: if the true offset is theta and the forward/return one-way delays are d1/d2, then
T2 = T1 + d1 + theta and T4 = T3 + d2 - theta. Substituting gives
    Offset = theta + (d1 - d2) / 2,   RTT = d1 + d2.
So the estimate is exact when the path is symmetric (d1 == d2), and otherwise off by (d1 - d2)/2,
which is bounded by RTT/2.  This is a fundamental limit of any two-way exchange.

Wall clock vs monotonic clock: wall-clock time (time.time_ns) is the quantity being synchronised and
is what T1..T4 contain. Monotonic time (time.monotonic_ns) never jumps, so it is used for timeouts
and for an independent local round-trip measurement. We NEVER set the operating-system clock; the
"logical clock" is a software layer: logical = wall + artificial_offset + applied_sync_offset.
"""
import time
from collections import deque


def compute_rtt_offset(t1, t2, t3, t4):
    """Return (rtt_ns, offset_ns) for one four-timestamp exchange."""
    rtt = (t4 - t1) - (t3 - t2)
    offset = ((t2 - t1) + (t3 - t4)) // 2
    return rtt, offset


class OffsetClock:
    """Wall clock with a configurable artificial offset (for ground-truth tests).

    now_ns() = real wall clock + offset_ns.  The real system clock is never modified.
    """

    def __init__(self, offset_ns=0):
        self.offset_ns = int(offset_ns)

    def now_ns(self):
        return time.time_ns() + self.offset_ns


class Sample:
    __slots__ = ("rtt_ns", "offset_ns")

    def __init__(self, rtt_ns, offset_ns):
        self.rtt_ns = rtt_ns
        self.offset_ns = offset_ns


class ClockSync:
    """Keeps recent samples and derives the offset applied to the logical clock.

    Filter (as in NTP's clock filter): among the last `window` samples, the one with the smallest
    RTT is trusted, because a small RTT bounds the asymmetry error (<= RTT/2). With window=1 the
    most recent sample is applied directly (no filtering).
    """

    def __init__(self, window=8):
        if window < 1:
            raise ValueError("window must be >= 1")
        self.samples = deque(maxlen=window)
        self.applied_offset_ns = 0
        self.synchronised = False

    def add_sample(self, rtt_ns, offset_ns):
        """Add a sample. Samples with negative RTT are impossible and are rejected."""
        if rtt_ns < 0:
            return False
        self.samples.append(Sample(rtt_ns, offset_ns))
        best = min(self.samples, key=lambda s: s.rtt_ns)
        self.applied_offset_ns = best.offset_ns
        self.synchronised = True
        return True

    def logical_time_ns(self, local_wall_ns):
        """Corrected (logical) time for a given local wall-clock reading."""
        return local_wall_ns + self.applied_offset_ns
