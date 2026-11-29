"""Unit tests for the RTT / offset maths, the clock filter and the metrics helpers."""
import unittest

import _path  # noqa: F401
from clock_sync import ClockSync, OffsetClock, compute_rtt_offset
from metrics import percentile, recovery_time, summarize

MS = 1_000_000


class TestRttOffset(unittest.TestCase):
    def test_symmetric_delay_exact(self):
        # true theta = +1000 ms (server ahead), d1 = d2 = 10 ms, server processing 1 ms
        theta, d = 1000 * MS, 10 * MS
        t1 = 5_000_000 * MS
        t2 = t1 + d + theta
        t3 = t2 + 1 * MS
        t4 = t3 + d - theta
        rtt, off = compute_rtt_offset(t1, t2, t3, t4)
        self.assertEqual(rtt, 2 * d)             # processing time is excluded
        self.assertEqual(off, theta)             # exact when the path is symmetric

    def test_negative_offset(self):
        theta, d = -2500 * MS, 3 * MS
        t1 = 9_000_000 * MS
        t2 = t1 + d + theta
        t3 = t2
        t4 = t3 + d - theta
        rtt, off = compute_rtt_offset(t1, t2, t3, t4)
        self.assertEqual((rtt, off), (2 * d, theta))

    def test_asymmetric_delay_error_is_half_difference(self):
        theta, d1, d2 = 200 * MS, 40 * MS, 10 * MS
        t1 = 1_000_000 * MS
        t2 = t1 + d1 + theta
        t3 = t2
        t4 = t3 + d2 - theta
        rtt, off = compute_rtt_offset(t1, t2, t3, t4)
        self.assertEqual(rtt, d1 + d2)
        self.assertEqual(off - theta, (d1 - d2) // 2)   # error = (d1-d2)/2, bounded by RTT/2
        self.assertLessEqual(abs(off - theta), rtt // 2)

    def test_zero_offset_zero_delay(self):
        self.assertEqual(compute_rtt_offset(10, 10, 10, 10), (0, 0))


class TestClockSync(unittest.TestCase):
    def test_min_rtt_sample_is_applied(self):
        cs = ClockSync(window=4)
        cs.add_sample(50 * MS, 25 * MS)    # congested sample, biased
        cs.add_sample(2 * MS, 1 * MS)      # best sample
        cs.add_sample(30 * MS, 12 * MS)
        self.assertEqual(cs.applied_offset_ns, 1 * MS)
        self.assertTrue(cs.synchronised)

    def test_window_one_uses_latest(self):
        cs = ClockSync(window=1)
        cs.add_sample(2 * MS, 1 * MS)
        cs.add_sample(30 * MS, 12 * MS)
        self.assertEqual(cs.applied_offset_ns, 12 * MS)

    def test_old_samples_expire(self):
        cs = ClockSync(window=2)
        cs.add_sample(1 * MS, 7 * MS)
        cs.add_sample(5 * MS, 8 * MS)
        cs.add_sample(6 * MS, 9 * MS)       # pushes the 1 ms sample out
        self.assertEqual(cs.applied_offset_ns, 8 * MS)

    def test_negative_rtt_rejected(self):
        cs = ClockSync()
        self.assertFalse(cs.add_sample(-1, 5))
        self.assertFalse(cs.synchronised)

    def test_logical_time(self):
        cs = ClockSync()
        cs.add_sample(1 * MS, 500 * MS)
        self.assertEqual(cs.logical_time_ns(1000), 1000 + 500 * MS)

    def test_bad_window(self):
        with self.assertRaises(ValueError):
            ClockSync(window=0)

    def test_offset_clock(self):
        import time
        c = OffsetClock(10_000 * MS)
        d = c.now_ns() - time.time_ns()
        self.assertAlmostEqual(d / MS, 10_000, delta=50)


class TestMetrics(unittest.TestCase):
    def test_percentile(self):
        xs = list(range(1, 101))
        self.assertAlmostEqual(percentile(xs, 50), 50.5)
        self.assertEqual(percentile(xs, 0), 1)
        self.assertEqual(percentile(xs, 100), 100)
        self.assertIsNone(percentile([], 50))
        self.assertEqual(percentile([7], 99), 7)

    @staticmethod
    def _row(ts, status, rtt=None, rnd=0, err=None):
        return {"ts_epoch": ts, "status": status, "rtt_ms": rtt, "client_id": "c1", "round": rnd,
                "attempt": 0, "offset_ms": 0.0 if rtt is not None else None,
                "raw_error_ms": err, "logical_error_ms": err}

    def test_summarize(self):
        rows = [self._row(0, "ok", 2.0, 0, 0.1), self._row(1, "timeout", None, 1),
                self._row(2, "ok", 4.0, 2, -0.3), self._row(3, "timeout", None, 3)]
        s = summarize(rows)
        self.assertEqual(s["attempts"], 4)
        self.assertEqual(s["ok"], 2)
        self.assertAlmostEqual(s["timeout_rate_pct"], 50.0)
        self.assertAlmostEqual(s["round_success_pct"], 50.0)
        self.assertEqual(s["rtt_min_ms"], 2.0)
        self.assertEqual(s["rtt_max_ms"], 4.0)
        self.assertAlmostEqual(s["rtt_avg_ms"], 3.0)
        self.assertAlmostEqual(s["raw_abs_err_max_ms"], 0.3)

    def test_recovery_time(self):
        rows = [self._row(t, "ok", 80.0) for t in range(0, 10)]            # slow during event
        rows += [self._row(10.0, "timeout"), self._row(11.0, "ok", 2.0), self._row(12.0, "ok", 2.0),
                 self._row(13.0, "ok", 2.0), self._row(14.0, "ok", 2.0)]
        # baseline 2 ms -> limit 4 ms; streak of 3 starts at t=11 -> 1 s after event end (10)
        self.assertAlmostEqual(recovery_time(rows, 10.0, 2.0), 1.0)

    def test_recovery_never(self):
        rows = [self._row(t, "timeout") for t in range(5)]
        self.assertIsNone(recovery_time(rows, 0.0, 2.0))


if __name__ == "__main__":
    unittest.main()
