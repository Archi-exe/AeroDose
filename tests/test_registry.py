"""Unit tests for the SQLite Registry persistence layer."""

import os
import sys
import tempfile
import unittest

SERVER_DIR = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "server"))
if SERVER_DIR not in sys.path:
    sys.path.insert(0, SERVER_DIR)

from registry import Registry  # noqa: E402


class TestRegistry(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmp.name, "test.db")
        self.reg = Registry(self.db_path)

    def tearDown(self):
        self._tmp.cleanup()

    def test_user_creation_and_login_variants(self):
        self.reg.create_user("Archi Test", "archi@example.com", "secret12", initials="AK", role="owner")
        self.assertEqual(self.reg.verify_user_login("AK", "secret12")["role"], "owner")
        self.assertEqual(self.reg.verify_user_login("archi test", "secret12")["initials"], "AK")
        self.assertEqual(self.reg.verify_user_login("archi@example.com", "secret12")["role"], "owner")
        self.assertIsNone(self.reg.verify_user_login("AK", "wrong"))
        self.assertIsNone(self.reg.verify_user_login("archie", "secret12"))

    def test_tare_weight_validation(self):
        chip = self.reg.create_chip("chip-01", "Scale 1", "KEY1", tare_weight_kg=19.0)
        self.assertEqual(chip["tare_weight_kg"], 19.0)
        with self.assertRaises(ValueError):
            self.reg.update_chip("chip-01", {"tare_weight_kg": -1.5})
        with self.assertRaises(ValueError):
            self.reg.update_chip("chip-01", {"tare_weight_kg": float("nan")})
        with self.assertRaises(ValueError):
            self.reg.update_chip("chip-01", {"tare_weight_kg": 999.0})
        cleared = self.reg.update_chip("chip-01", {"tare_weight_kg": ""})
        self.assertIsNone(cleared["tare_weight_kg"])

    def test_soft_remove_and_undo(self):
        self.reg.create_user("Chef", "chef@example.com", "pw1234", initials="CH")
        self.reg.create_chip("stove-01", "Stove", "K1", owner_email="chef@example.com")
        self.assertEqual(len(self.reg.list_chips_for_owner("chef@example.com")), 1)

        self.reg.soft_remove_chip_from_owner("stove-01", "chef@example.com", undo_days=7)
        self.assertEqual(len(self.reg.list_chips_for_owner("chef@example.com")), 0)
        self.assertEqual(len(self.reg.list_removed_chips_for_owner("chef@example.com")), 1)

        self.reg.undo_remove_chip("stove-01", "chef@example.com")
        self.assertEqual(len(self.reg.list_chips_for_owner("chef@example.com")), 1)

    def test_password_reset_token_single_use(self):
        self.reg.create_user("Ops", "ops@example.com", "oldpw", initials="OP")
        reset = self.reg.create_password_reset("OP", ttl_minutes=15)
        self.reg.reset_password_with_code("OP", reset["code"], "newpw123")
        self.assertIsNone(self.reg.verify_user_login("OP", "oldpw"))
        self.assertIsNotNone(self.reg.verify_user_login("OP", "newpw123"))
        with self.assertRaises(ValueError):
            self.reg.reset_password_with_code("OP", reset["code"], "otherpw")

    def test_ensure_chip_online_auto_registers(self):
        chip, ok = self.reg.ensure_chip_online("auto-01", "MYKEY")
        self.assertTrue(ok)
        self.assertTrue(chip["logging_enabled"])
        _, bad_ok = self.reg.ensure_chip_online("auto-01", "WRONG")
        self.assertFalse(bad_ok)

    def test_activity_calendar_and_date_query(self):
        self.reg.create_chip("cal-01", "Cal Chip", "KC")
        # 2026-12-30T10:00:00+05:30 = 1798605000
        self.reg.store_measurement({
            "received_at_utc": "2026-12-30T10:00:00+05:30",
            "measured_at": "2026-12-30T10:00:00+05:30",
            "unix_ts": 1798605000,
            "time_synced": 1,
            "aerochip_id": "cal-01",
            "cylinder_name": "Cyl A",
            "gross_mass_kg": 30.2,
            "quality": "OK_STABLE",
            "source": "live",
            "transport": "wifi",
            "is_simulated": 1,
            "login_ok": 1,
        })
        cal = self.reg.get_activity_calendar(["cal-01"], tz_offset_min=330)
        self.assertEqual(cal["days"].get("2026-12-30"), 1)
        rows = self.reg.get_measurements_for_date(["cal-01"], "2026-12-30", tz_offset_min=330)
        self.assertEqual(len(rows), 1)
        with self.assertRaises(ValueError):
            self.reg.get_measurements_for_date(["cal-01"], "invalid-date")

    def test_batch_recent_measurements_eliminates_n_plus_one(self):
        self.reg.create_chip("b-1", "B1", "K1")
        self.reg.create_chip("b-2", "B2", "K2")
        for i in range(5):
            for cid in ("b-1", "b-2"):
                self.reg.store_measurement({
                    "received_at_utc": "2026-12-30T10:00:00+05:30",
                    "measured_at": "2026-12-30T10:00:00+05:30",
                    "unix_ts": 1798605000 + i * 60,
                    "time_synced": 1,
                    "aerochip_id": cid,
                    "gross_mass_kg": 30.0 - i * 0.1,
                    "quality": "OK_STABLE",
                    "source": "live",
                    "transport": "wifi",
                    "is_simulated": 1,
                    "login_ok": 1,
                })
        batch = self.reg.get_recent_measurements_batch(["b-1", "b-2"], limit_per_chip=3)
        self.assertEqual(len(batch["b-1"]), 3)
        self.assertEqual(len(batch["b-2"]), 3)
        # Returned chronologically (ascending unix_ts)
        self.assertLess(batch["b-1"][0]["unix_ts"], batch["b-1"][-1]["unix_ts"])


if __name__ == "__main__":
    unittest.main()
