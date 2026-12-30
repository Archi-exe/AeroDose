"""Unit and API tests for AeroDose Matter bridge mapping and endpoints."""

import os
import sys
import tempfile
import unittest

SERVER_DIR = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "server"))
if SERVER_DIR not in sys.path:
    sys.path.insert(0, SERVER_DIR)

import matter_bridge as mb  # noqa: E402
import registry as reg_mod  # noqa: E402
import server as srv_mod  # noqa: E402
import telemetry as tel_mod  # noqa: E402


class TestMatterBridge(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmp.name, "matter.db")
        self.csv_path = os.path.join(self._tmp.name, "matter.csv")
        self.reg = reg_mod.Registry(self.db_path)
        self.store = tel_mod.TelemetryStore(self.reg, self.csv_path)
        self.store.init_state()
        self.app = srv_mod.create_app(self.reg, self.store)
        self.client = self.app.test_client()

        self.reg.create_user("Owner", "owner@example.com", "ownerpw", initials="OW", role="owner")
        self.reg.create_user("Chef", "chef@example.com", "chefpw", initials="CH", role="customer")
        self.reg.create_chip("tandoor-01", "Tandoor", "K1", cylinder_name="19kg Cyl A", tare_weight_kg=19.0)
        self.reg.create_chip("notare-02", "Bench", "K2", cylinder_name="Unassigned Cylinder", tare_weight_kg=None)
        self._orig_token = os.environ.get("AERODOSE_MATTER_TOKEN")
        os.environ["AERODOSE_MATTER_TOKEN"] = "test-matter-tok"

    def tearDown(self):
        if self._orig_token is None:
            os.environ.pop("AERODOSE_MATTER_TOKEN", None)
        else:
            os.environ["AERODOSE_MATTER_TOKEN"] = self._orig_token
        self._tmp.cleanup()

    def test_endpoint_id_is_deterministic_and_avoids_reserved_0_1(self):
        used1: set[int] = set()
        used2: set[int] = set()
        ep1 = mb.derive_endpoint_number("tandoor-01", used1)
        ep2 = mb.derive_endpoint_number("tandoor-01", used2)
        self.assertEqual(ep1, ep2)
        self.assertGreaterEqual(ep1, 2)

    def test_missing_tare_stays_null_in_vendor_cluster(self):
        ep = mb.station_to_matter_endpoint({
            "aerochip_id": "notare-02",
            "chip_name": "Bench",
            "cylinder_name": "Unassigned Cylinder",
            "gross_mass_kg": "25.00",
            "tare_weight_kg": "",
            "est_lpg_kg": "",
            "seconds_since_seen": 3,
            "logging_enabled": True,
            "status": "ONLINE",
            "quality": "OK_STABLE",
            "probabilistic": {},
        }, 42)
        lpg = ep["clusters"][mb.MATTER_LPG_CLUSTER_ID]
        self.assertEqual(lpg["grossMassGrams"], 25000)
        self.assertIsNone(lpg["tareWeightGrams"])
        self.assertIsNone(lpg["estLpgGrams"])
        self.assertIsNone(lpg["estLpgPercent"])
        self.assertTrue(lpg["isSimulated"])

    def test_matter_api_auth_and_two_way_logging_toggle(self):
        # Unauthenticated request rejected
        self.assertEqual(self.client.get("/api/v1/matter/state").status_code, 401)

        # Customer rejected
        self.client.post("/api/v1/portal/login", json={"mode": "user", "identifier": "CH", "password": "chefpw"})
        self.assertEqual(self.client.get("/api/v1/matter/state").status_code, 403)

        # Headless bridge token allowed
        hdr = {"X-Matter-Token": "test-matter-tok"}
        r = self.client.get("/api/v1/matter/state", headers=hdr)
        self.assertEqual(r.status_code, 200)
        data = r.get_json()
        self.assertFalse(data["certified"])
        self.assertEqual(data["bridge"]["vendor_id"], "0xFFF1")
        self.assertEqual(data["endpoint_count"], 2)

        # Two-way Matter OnOff -> logging_enabled
        t = self.client.post(
            "/api/v1/matter/endpoints/tandoor-01/logging",
            headers=hdr,
            json={"logging_enabled": False},
        )
        self.assertEqual(t.status_code, 200)
        self.assertFalse(t.get_json()["logging_enabled"])
        self.assertFalse(self.reg.get_chip("tandoor-01")["logging_enabled"])


if __name__ == "__main__":
    unittest.main()
