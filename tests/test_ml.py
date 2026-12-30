"""Unit and API tests for AeroDose ML-assisted LPG forecasting."""

import math
import os
import sys
import tempfile
import unittest

SERVER_DIR = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "server"))
if SERVER_DIR not in sys.path:
    sys.path.insert(0, SERVER_DIR)

import ml_forecast as mlf  # noqa: E402
import registry as reg_mod  # noqa: E402
import server as srv_mod  # noqa: E402
import telemetry as tel_mod  # noqa: E402


def _make_synthetic_kitchen_rows(count_bins: int = 40, start_ts: int = 1_798_560_000) -> list[dict]:
    """Generate clean 15-minute synthetic readings with realistic IST meal peaks."""
    rows = []
    mass = 38.0
    for i in range(count_bins):
        ts = start_ts + i * 900
        # Periodic demand wave (0.2 -> 1.1 kg/hr)
        rate = 0.6 + 0.4 * math.sin(2.0 * math.pi * (i % 24) / 24.0)
        if i > 0:
            mass = max(19.5, mass - rate * 0.25)
        rows.append({
            "received_at_utc": "2026-12-30T10:00:00+05:30",
            "measured_at": "2026-12-30T10:00:00+05:30",
            "unix_ts": ts,
            "time_synced": 1,
            "aerochip_id": "ml-chip",
            "cylinder_name": "19kg Test Cyl",
            "gross_mass_kg": round(mass, 3),
            "quality": "OK_STABLE",
            "source": "live",
            "transport": "virtual_sim",
            "is_simulated": 1,
            "login_ok": 1,
        })
    return rows


class TestMLForecast(unittest.TestCase):
    def test_build_training_samples_filters_refills_and_builds_causal_lags(self):
        rows = _make_synthetic_kitchen_rows(20)
        # Inject an upward refill jump (+8 kg) and a massive spike
        rows[10]["gross_mass_kg"] = rows[9]["gross_mass_kg"] + 8.0
        ds = mlf.build_training_samples(rows, bin_seconds=900)
        self.assertGreater(ds["dropped_outliers"], 0)
        self.assertGreater(len(ds["X"]), 10)
        self.assertEqual(len(ds["X"][0]), len(mlf.FEATURE_NAMES))
        self.assertTrue(ds["is_simulated"])

    def test_sparse_chip_returns_not_ready(self):
        rows = _make_synthetic_kitchen_rows(4)
        ds = mlf.build_training_samples(rows, bin_seconds=900)
        self.assertLess(len(ds["X"]), mlf.MIN_SAMPLES)

    @unittest.skipUnless(mlf.ML_AVAILABLE, "optional scikit-learn not installed")
    def test_train_predict_and_rbac_api(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "ml.db")
            csv_path = os.path.join(tmp, "ml.csv")
            model_path = os.path.join(tmp, "models", "test_ml.pkl")
            reg = reg_mod.Registry(db_path)
            store = tel_mod.TelemetryStore(reg, csv_path)
            store.init_state()
            ml_mgr = mlf.MLForecastManager(artifact_path=model_path)

            reg.create_user("Owner", "owner@example.com", "ownerpw", initials="OW", role="owner")
            reg.create_user("Chef", "chef@example.com", "chefpw", initials="CH", role="customer")
            reg.create_user("Other", "other@example.com", "otherpw", initials="OT", role="customer")
            reg.create_chip("ml-chip", "ML Scale", "K1", owner_email="chef@example.com", tare_weight_kg=19.0)
            reg.create_chip("notare", "No Tare", "K2", owner_email="chef@example.com", tare_weight_kg=None)

            for r in _make_synthetic_kitchen_rows(36):
                reg.store_measurement(r)
                reg.store_measurement({**r, "aerochip_id": "notare"})

            app = srv_mod.create_app(reg, store, ml_mgr)
            client = app.test_client()

            # Unauthenticated rejected
            self.assertEqual(client.get("/api/v1/ml/status").status_code, 401)

            # Customer cannot trigger training
            client.post("/api/v1/portal/login", json={"mode": "user", "identifier": "CH", "password": "chefpw"})
            self.assertEqual(client.post("/api/v1/ml/train").status_code, 403)

            # Owner trains all 3 models
            client.post("/api/v1/portal/login", json={"mode": "user", "identifier": "OW", "password": "ownerpw"})
            tr = client.post("/api/v1/ml/train")
            self.assertEqual(tr.status_code, 200)
            status = tr.get_json()
            self.assertTrue(status["trained"])
            self.assertTrue(status["chips"]["ml-chip"]["ready"])
            self.assertEqual(set(status["chips"]["ml-chip"]["models"].keys()), {"ridge", "hgb", "rf"})

            # Forecast with known tare returns numeric burn & ETA + sparkline curve
            pr = client.get("/api/v1/ml/predict?aerochip_id=ml-chip&model=hgb&horizon=6h")
            self.assertEqual(pr.status_code, 200)
            pred = pr.get_json()
            self.assertTrue(pred["ready"])
            self.assertTrue(pred["is_simulated"])
            self.assertGreater(pred["predicted_burn_kg"], 0.0)
            self.assertIsNotNone(pred["eta_hrs"])
            self.assertGreaterEqual(len(pred["forecast_points"]), 2)

            # Missing tare never fabricates ETA
            pr_nt = client.get("/api/v1/ml/predict?aerochip_id=notare&model=ridge&horizon=24h")
            self.assertEqual(pr_nt.get_json()["eta_text"], "Set tare")
            self.assertIsNone(pr_nt.get_json()["eta_hrs"])
            self.assertEqual(pr_nt.get_json()["horizon_confidence"], "extrapolated")

            # Another customer cannot predict someone else's chip
            client.post("/api/v1/portal/login", json={"mode": "user", "identifier": "OT", "password": "otherpw"})
            self.assertEqual(client.get("/api/v1/ml/predict?aerochip_id=ml-chip").status_code, 403)


if __name__ == "__main__":
    unittest.main()
