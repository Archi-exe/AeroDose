"""Integration tests for the Flask API using isolated temporary DB & CSV files."""

import gzip
import os
import sys
import tempfile
import time
import unittest

SERVER_DIR = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "server"))
if SERVER_DIR not in sys.path:
    sys.path.insert(0, SERVER_DIR)

import registry as reg_mod  # noqa: E402
import server as srv_mod  # noqa: E402
import telemetry as tel_mod  # noqa: E402


class TestAeroDoseAPI(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmp.name, "api.db")
        self.csv_path = os.path.join(self._tmp.name, "api.csv")
        self.reg = reg_mod.Registry(self.db_path)
        self.store = tel_mod.TelemetryStore(self.reg, self.csv_path)
        self.store.init_state()
        self.app = srv_mod.create_app(self.reg, self.store)
        self.client = self.app.test_client()

        self.reg.create_user("Owner", "owner@example.com", "ownerpw", initials="OW", role="owner")
        self.reg.create_user("Kitchen", "kitchen@example.com", "custpw", initials="KI", role="customer")
        self.reg.create_chip("chip-a", "Tandoor", "KEY-A", owner_email="kitchen@example.com", tare_weight_kg=19.0)

    def tearDown(self):
        self._tmp.cleanup()

    def _login(self, identifier: str, password: str):
        return self.client.post(
            "/api/v1/portal/login",
            json={"mode": "user", "identifier": identifier, "password": password},
        )

    def test_ingest_dedup_and_batch_replay(self):
        now = int(time.time())
        iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))
        rec = {
            "aerochip_id": "chip-a",
            "chip_key": "KEY-A",
            "seq": 1,
            "boot_count": 1,
            "measured_at": iso,
            "time_synced": True,
            "unix_ts": now,
            "gross_mass_kg": 31.5,
            "quality": "OK_STABLE",
            "source": "live",
        }
        r1 = self.client.post("/api/v1/measurements", json=rec)
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.get_json()["saved"], 1)
        self.assertTrue(r1.get_json()["login_ok"])

        # Exact duplicate retry must be idempotent
        r2 = self.client.post("/api/v1/measurements", json=rec)
        self.assertEqual(r2.get_json()["duplicates"], 1)
        self.assertEqual(r2.get_json()["saved"], 0)

        # Batch replay with 1 duplicate + 1 new
        r3 = self.client.post("/api/v1/measurements/batch", json={
            "aerochip_id": "chip-a",
            "records": [
                {**rec, "source": "replayed"},
                {**rec, "seq": 2, "gross_mass_kg": 31.2, "source": "replayed"},
            ],
        })
        self.assertEqual(r3.get_json()["duplicates"], 1)
        self.assertEqual(r3.get_json()["saved"], 1)

        # Legacy /data endpoint compatibility
        r4 = self.client.post("/data", json={"timestamp": "UNSYNCED_9s", "weight": 30.8})
        self.assertEqual(r4.status_code, 200)

    def test_paused_chip_two_way_ping(self):
        self.reg.update_chip("chip-a", {"logging_enabled": False})
        ping = self.client.get("/api/v1/ping?aerochip_id=chip-a", headers={"X-AeroChip-Key": "KEY-A"})
        self.assertEqual(ping.status_code, 200)
        self.assertEqual(ping.get_json()["status"], "paused")
        self.assertFalse(ping.get_json()["logging_enabled"])

    def test_rbac_owner_vs_customer(self):
        # Unauthenticated dashboard rejected
        self.assertEqual(self.client.get("/api/v1/dashboard").status_code, 401)

        # Customer cannot access owner endpoints
        self._login("KI", "custpw")
        self.assertEqual(self.client.get("/api/v1/dashboard").status_code, 403)
        self.assertEqual(
            self.client.post("/api/v1/settings/font-theme", json={"font_theme": "studio"}).status_code,
            403,
        )
        # Customer CAN read own portal data
        pd = self.client.get("/api/v1/portal/data")
        self.assertEqual(pd.status_code, 200)
        self.assertEqual(len(pd.get_json()["chips"]), 1)

        # Owner can access dashboard & change global font theme
        self._login("OW", "ownerpw")
        dd = self.client.get("/api/v1/dashboard")
        self.assertEqual(dd.status_code, 200)
        self.assertIn("stations", dd.get_json())
        ft = self.client.post("/api/v1/settings/font-theme", json={"font_theme": "studio"})
        self.assertEqual(ft.status_code, 200)
        self.assertEqual(self.client.get("/api/v1/settings/font-theme").get_json()["font_theme"], "studio")

    def test_android_redirect_and_desktop_override(self):
        r = self.client.get("/", headers={"User-Agent": "Mozilla/5.0 (Linux; Android 14; Pixel 8)"})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r.headers["Location"].startswith("/app"))

        r2 = self.client.get("/?desktop=1", headers={"User-Agent": "Mozilla/5.0 (Linux; Android 14)"})
        self.assertEqual(r2.status_code, 200)
        self.assertIn("ad_prefer_desktop=1", r2.headers.get("Set-Cookie", ""))

    def test_html_routes_never_cached_and_security_headers(self):
        r = self.client.get("/", headers={"Accept-Encoding": "gzip"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers.get("Content-Encoding"), "gzip")
        self.assertEqual(r.headers.get("X-Content-Type-Options"), "nosniff")
        cc = r.headers.get("Cache-Control", "")
        self.assertIn("no-store", cc)
        self.assertNotIn("604800", cc)
        body = gzip.decompress(r.data).decode("utf-8")
        self.assertIn("AeroDose", body)

    def test_json_etag_304_negotiation(self):
        self._login("OW", "ownerpw")
        r1 = self.client.get("/api/v1/dashboard")
        self.assertEqual(r1.status_code, 200)
        etag = r1.headers.get("ETag")
        self.assertTrue(etag)
        r2 = self.client.get("/api/v1/dashboard", headers={"If-None-Match": etag})
        self.assertEqual(r2.status_code, 304)
        self.assertEqual(r2.data, b"")


if __name__ == "__main__":
    unittest.main()
