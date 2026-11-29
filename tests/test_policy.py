"""Unit tests for the controller's pure auto-policy logic (no Ryu required)."""
import unittest

import _path  # noqa: F401
from policy import AutoPolicy


class TestAutoPolicy(unittest.TestCase):
    def test_enables_priority_on_congestion(self):
        p = AutoPolicy(0.7, 0.3, hold_up=2, hold_down=2)
        self.assertIsNone(p.update(0.9, "none"))          # 1st high interval: wait
        self.assertEqual(p.update(0.95, "none"), "priority")

    def test_single_spike_ignored_with_hold(self):
        p = AutoPolicy(0.7, 0.3, hold_up=2, hold_down=2)
        self.assertIsNone(p.update(0.9, "none"))
        self.assertIsNone(p.update(0.1, "none"))          # streak broken
        self.assertIsNone(p.update(0.9, "none"))

    def test_disables_after_calm_period(self):
        p = AutoPolicy(0.7, 0.3, hold_up=1, hold_down=3)
        out = [p.update(0.1, "priority") for _ in range(3)]
        self.assertEqual(out, [None, None, "none"])

    def test_hysteresis_band_keeps_state(self):
        p = AutoPolicy(0.7, 0.3, hold_up=1, hold_down=1)
        self.assertIsNone(p.update(0.5, "none"))          # between thresholds: stay
        self.assertIsNone(p.update(0.5, "priority"))

    def test_invalid_thresholds(self):
        with self.assertRaises(ValueError):
            AutoPolicy(0.3, 0.7)


if __name__ == "__main__":
    unittest.main()
