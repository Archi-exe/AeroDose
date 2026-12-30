"""Unit tests for the adaptive-timeframe probabilistic depletion forecast engine."""

import os
import sys
import unittest

SERVER_DIR = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "server"))
if SERVER_DIR not in sys.path:
    sys.path.insert(0, SERVER_DIR)

from prediction import compute_probabilistic_prediction, ols_rate  # noqa: E402


def _make_series(
    start_ts: int,
    step_sec: int,
    masses: list[float],
    quality: str = "OK_STABLE",
    synced: bool = True,
) -> list[dict]:
    return [
        {
            "unix_ts": start_ts + i * step_sec,
            "time_synced": synced,
            "gross_mass_kg": m,
            "quality": quality,
        }
        for i, m in enumerate(masses)
    ]


class TestPredictionEngine(unittest.TestCase):
    def test_insufficient_points_not_ready(self):
        rows = _make_series(1_770_000_000, 300, [30.0, 29.8, 29.6])
        res = compute_probabilistic_prediction(rows, tare=19.0)
        self.assertFalse(res["ready"])
        self.assertIsNone(res["rate_p50"])
        self.assertEqual(res["eta_p50"], "—")

    def test_steady_burn_with_known_tare(self):
        # 0.5 kg/hr steady burn over 2 hours (25 samples @ 5 min)
        start_ts = 1_770_000_000
        masses = [30.0 - 0.5 * (i * 300 / 3600.0) for i in range(25)]
        rows = _make_series(start_ts, 300, masses)
        res = compute_probabilistic_prediction(rows, tare=19.0)
        self.assertTrue(res["ready"])
        self.assertAlmostEqual(res["rate_p50"], 0.50, places=2)
        self.assertGreater(res["r2"], 0.99)
        self.assertIsNotNone(res["eta_p50_hrs"])
        # Remaining = 29.0 - 19.0 = 10.0 kg -> 20.0 hr at 0.5 kg/hr
        self.assertAlmostEqual(res["eta_p50_hrs"], 20.0, delta=0.5)
        self.assertLess(res["eta_p10_hrs"], res["eta_p50_hrs"])
        self.assertGreater(res["eta_p90_hrs"], res["eta_p50_hrs"])

    def test_idle_cylinder_returns_idle(self):
        rows = _make_series(1_770_000_000, 300, [25.0] * 12)
        res = compute_probabilistic_prediction(rows, tare=19.0)
        self.assertTrue(res["ready"])
        self.assertEqual(res["rate_p50"], 0.0)
        self.assertEqual(res["eta_p50"], "Idle")

    def test_missing_tare_never_fabricates_eta(self):
        masses = [30.0 - 0.6 * (i * 300 / 3600.0) for i in range(15)]
        rows = _make_series(1_770_000_000, 300, masses)
        res = compute_probabilistic_prediction(rows, tare=None)
        self.assertTrue(res["ready"])
        self.assertAlmostEqual(res["rate_p50"], 0.60, places=2)
        self.assertEqual(res["eta_p50"], "Set tare")
        self.assertIsNone(res["eta_p50_hrs"])

    def test_explicit_step_change_resets_segment(self):
        t0 = 1_770_000_000
        old_seg = _make_series(t0, 300, [21.0, 20.5, 20.0, 19.5])
        swap = [{
            "unix_ts": t0 + 4 * 300,
            "time_synced": True,
            "gross_mass_kg": 38.0,
            "quality": "STEP_CHANGE",
        }]
        new_seg = _make_series(t0 + 5 * 300, 300, [37.9, 37.8])
        res = compute_probabilistic_prediction(old_seg + swap + new_seg, tare=19.0)
        self.assertFalse(res["ready"])
        self.assertEqual(res["pts_used"], 2)

    def test_implicit_refill_jump_resets_segment(self):
        t0 = 1_770_000_000
        # Unflagged +12 kg cylinder swap without STEP_CHANGE quality flag
        old_seg = _make_series(t0, 300, [22.0, 21.5, 21.0, 20.5])
        new_seg = _make_series(t0 + 4 * 300, 300, [32.5, 32.4, 32.3])
        res = compute_probabilistic_prediction(old_seg + new_seg, tare=19.0)
        self.assertFalse(res["ready"])
        self.assertEqual(res["pts_used"], 3)

    def test_out_of_order_timestamps_sorted_chronologically(self):
        t0 = 1_770_000_000
        masses = [30.0 - 0.5 * (i * 300 / 3600.0) for i in range(12)]
        rows = list(reversed(_make_series(t0, 300, masses)))
        res = compute_probabilistic_prediction(rows, tare=19.0)
        self.assertTrue(res["ready"])
        self.assertAlmostEqual(res["rate_p50"], 0.50, places=2)

    def test_regime_shift_stops_before_stale_idle_hours(self):
        t0 = 1_770_000_000
        # 4 hours flat idle, followed by 1 hour active burn at ~1.0 kg/hr
        idle = [30.0 for _ in range(48)]
        active = [30.0 - 1.0 * ((i + 1) * 300 / 3600.0) for i in range(12)]
        rows = _make_series(t0, 300, idle + active)
        res = compute_probabilistic_prediction(rows, tare=19.0)
        self.assertTrue(res["ready"])
        self.assertTrue(res["regime_trimmed"])
        # Active burn rate should stay near 1.0 kg/hr rather than diluted to ~0.2 kg/hr
        self.assertGreater(res["rate_p50"], 0.70)

    def test_ols_rate_rejects_fewer_than_three_points(self):
        self.assertIsNone(ols_rate(_make_series(1_770_000_000, 300, [30.0, 29.0])))


if __name__ == "__main__":
    unittest.main()
