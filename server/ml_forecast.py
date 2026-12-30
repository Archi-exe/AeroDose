"""ML-assisted LPG consumption & depletion forecasting module for AeroDose.

Trains and evaluates 3 scikit-learn regressors strictly chronologically (no shuffling,
zero future leakage) on 15-minute median-resampled telemetry intervals:
  - `ridge` : StandardScaler + Ridge Regression (linear, stable on small datasets)
  - `hgb`   : HistGradientBoostingRegressor (non-linear meal-peak interactions)
  - `rf`    : RandomForestRegressor (bagged ensemble, robust to noisy intervals)

Design principles:
  - **Honest baseline:** Every model is scored out-of-sample (last 20% chronological
    holdout) on MAE & RMSE (kg/hr) against a constant trailing-mean baseline.
  - **Honest data limits:** Chips with fewer than `MIN_SAMPLES` clean intervals return
    `ready: False` instead of fabricated predictions. Simulated data (`is_simulated=1`)
    is flagged explicitly, and horizons wider than observed history are marked
    `horizon_confidence: "extrapolated"`.
  - **Zero fabrication when tare is missing:** Remaining LPG / depletion ETA is only
    computed when `tare_weight_kg` is known.
  - **Optional dependency:** If `numpy` or `scikit-learn` is not installed, the base
    Flask server and CI still run cleanly (`ML_AVAILABLE = False`).

CLI usage:
  /home/archy/.venvs/molten/bin/python server/ml_forecast.py --train
"""

from __future__ import annotations

import argparse
from datetime import datetime
import math
import os
import pickle
import threading
import time

import config

try:
    import numpy as np
    from sklearn.ensemble import HistGradientBoostingRegressor, RandomForestRegressor
    from sklearn.linear_model import Ridge
    from sklearn.pipeline import Pipeline
    from sklearn.preprocessing import StandardScaler

    ML_AVAILABLE = True
    ML_IMPORT_ERROR = ""
except ImportError as exc:
    np = None  # type: ignore[assignment]
    ML_AVAILABLE = False
    ML_IMPORT_ERROR = str(exc)

MODEL_DIR = os.path.join(os.path.dirname(config.DB_FILE), "models")
MODEL_ARTIFACT_PATH = os.path.join(MODEL_DIR, "aerodose_ml.pkl")

BIN_SECONDS = 900  # 15-minute resampled bins
MAX_GAP_HOURS = 1.5
MAX_PHYSICAL_RATE_KG_HR = 4.0  # Reject overlapped simulator restarts / step spikes
REFILL_JUMP_KG = 0.40          # Upward jump between 15m bins implies refill/overlap
MIN_SAMPLES = 15               # Minimum clean intervals required to train a chip model

MODEL_LABELS = {
    "ridge": "Ridge Regression",
    "hgb": "Gradient Boosting",
    "rf": "Random Forest",
}
HORIZON_HOURS = {
    "6h": 6,
    "24h": 24,
    "7d": 168,
}
FEATURE_NAMES = [
    "hour_sin",
    "hour_cos",
    "dow_sin",
    "dow_cos",
    "is_weekend",
    "lag_rate_prev",
    "roll_rate_1h",
    "roll_rate_3h",
]


def _ist_time_features(unix_ts: int) -> tuple[float, float, float, float, float]:
    """Compute cyclical IST hour & weekday features (strictly deterministic)."""
    dt = datetime.fromtimestamp(int(unix_ts), tz=config.IST_TZ)
    hour = dt.hour + dt.minute / 60.0
    dow = dt.weekday()
    hour_rad = 2.0 * math.pi * hour / 24.0
    dow_rad = 2.0 * math.pi * dow / 7.0
    is_weekend = 1.0 if dow >= 5 else 0.0
    return (
        math.sin(hour_rad),
        math.cos(hour_rad),
        math.sin(dow_rad),
        math.cos(dow_rad),
        is_weekend,
    )


def build_training_samples(raw_rows: list[dict], bin_seconds: int = BIN_SECONDS) -> dict:
    """Resample chronological readings into clean causal `(X, y, ts, is_simulated)` samples.

    Each `raw_row` expects keys: `unix_ts`, `gross_mass_kg`, `quality`, `is_simulated`.
    Pure Python (works even when scikit-learn is absent so CI can unit-test it directly).
    """
    if not raw_rows:
        return {"X": [], "y": [], "ts": [], "rates_raw": [], "span_hours": 0.0, "is_simulated": True, "dropped_outliers": 0}

    # Group valid readings into regular UTC-aligned bins (skipping STEP_CHANGE packets)
    bins: dict[int, list[float]] = {}
    sim_count = 0
    total_valid = 0
    for r in raw_rows:
        if r.get("quality") not in ("OK_STABLE", "OK_NOISY"):
            continue
        ts_val = r.get("unix_ts")
        mass_val = r.get("gross_mass_kg")
        if ts_val in (None, "") or mass_val in (None, ""):
            continue
        try:
            ts_int = int(ts_val)
            mass_f = float(mass_val)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(mass_f):
            continue
        b_key = (ts_int // bin_seconds) * bin_seconds
        bins.setdefault(b_key, []).append(mass_f)
        total_valid += 1
        if int(r.get("is_simulated", 1)):
            sim_count += 1

    keys = sorted(bins.keys())
    if len(keys) < 2:
        return {
            "X": [],
            "y": [],
            "ts": [],
            "rates_raw": [],
            "span_hours": 0.0,
            "is_simulated": (sim_count > 0) if total_valid else True,
            "dropped_outliers": 0,
        }

    # Median mass per bin rejects single-sample vibration/HX711 spikes
    def median(vals: list[float]) -> float:
        s = sorted(vals)
        mid = len(s) // 2
        return s[mid] if len(s) % 2 == 1 else 0.5 * (s[mid - 1] + s[mid])

    bin_medians = {k: median(bins[k]) for k in keys}
    span_hours = (keys[-1] - keys[0]) / 3600.0

    # Derive clean interval burn rates (kg/hr), resetting causal lags across gaps/refills
    segments: list[list[tuple[int, float]]] = []
    cur_seg: list[tuple[int, float]] = []
    dropped = 0
    for a, b in zip(keys, keys[1:]):
        dt_hr = (b - a) / 3600.0
        if dt_hr <= 0 or dt_hr > MAX_GAP_HOURS:
            if cur_seg:
                segments.append(cur_seg)
                cur_seg = []
            continue
        m1, m2 = bin_medians[a], bin_medians[b]
        if (m2 - m1) >= REFILL_JUMP_KG:
            dropped += 1
            if cur_seg:
                segments.append(cur_seg)
                cur_seg = []
            continue
        rate = (m1 - m2) / dt_hr
        if rate < -0.5 or rate > MAX_PHYSICAL_RATE_KG_HR:
            dropped += 1
            continue
        cur_seg.append((b, max(0.0, rate)))
    if cur_seg:
        segments.append(cur_seg)

    X_rows: list[list[float]] = []
    y_vals: list[float] = []
    ts_vals: list[int] = []
    all_rates: list[float] = []
    win_1h = max(1, int(round(3600 / bin_seconds)))
    win_3h = max(2, int(round(10800 / bin_seconds)))

    for seg in segments:
        hist: list[float] = []
        for ts_b, rate in seg:
            all_rates.append(rate)
            # Causal features use strictly `hist` (observations BEFORE `ts_b`)
            if hist:
                h_sin, h_cos, d_sin, d_cos, is_wk = _ist_time_features(ts_b)
                lag1 = hist[-1]
                r1h = sum(hist[-win_1h:]) / min(len(hist), win_1h)
                r3h = sum(hist[-win_3h:]) / min(len(hist), win_3h)
                X_rows.append([h_sin, h_cos, d_sin, d_cos, is_wk, lag1, r1h, r3h])
                y_vals.append(rate)
                ts_vals.append(ts_b)
            hist.append(rate)

    return {
        "X": X_rows,
        "y": y_vals,
        "ts": ts_vals,
        "rates_raw": all_rates,
        "span_hours": round(span_hours, 2),
        "is_simulated": (sim_count / total_valid) > 0.5 if total_valid else True,
        "dropped_outliers": dropped,
    }


def _make_estimator(model_key: str):
    """Instantiate one of the 3 supported scikit-learn regressors."""
    if model_key == "ridge":
        return Pipeline([("scaler", StandardScaler()), ("model", Ridge(alpha=1.0))])
    if model_key == "hgb":
        return HistGradientBoostingRegressor(
            max_depth=4,
            max_iter=100,
            learning_rate=0.08,
            min_samples_leaf=5,
            random_state=42,
        )
    if model_key == "rf":
        return RandomForestRegressor(
            n_estimators=120,
            max_depth=8,
            min_samples_leaf=2,
            random_state=42,
            n_jobs=1,
        )
    raise ValueError(f"Unknown model key '{model_key}'")


def _mae_rmse(y_true, y_pred) -> tuple[float, float]:
    errs = np.abs(y_true - y_pred)
    mae = float(np.mean(errs))
    rmse = float(np.sqrt(np.mean((y_true - y_pred) ** 2)))
    return mae, rmse


def _fmt_hours(hours: float) -> str:
    if hours > 168:
        return "> 7 d"
    if hours >= 48:
        return f"{hours / 24.0:.1f} d"
    return f"{hours:.1f} h"


def _load_chip_rows(registry, aerochip_id: str) -> list[dict]:
    """Read synced raw telemetry chronologically for one AeroChip."""
    with registry._lock, registry._connect() as conn:
        rows = conn.execute(
            """
            SELECT unix_ts, gross_mass_kg, quality, is_simulated
            FROM measurements
            WHERE aerochip_id = ? AND time_synced = 1 AND unix_ts IS NOT NULL
            ORDER BY unix_ts ASC, id ASC
            """,
            (aerochip_id,),
        ).fetchall()
    return [dict(r) for r in rows]


class MLForecastManager:
    """Thread-safe trainer, artifact cache, and recursive forecaster."""

    def __init__(self, artifact_path: str = MODEL_ARTIFACT_PATH):
        self.artifact_path = artifact_path
        self._lock = threading.Lock()
        self._bundle: dict | None = None
        if ML_AVAILABLE and os.path.exists(self.artifact_path):
            self._load_artifact()

    def _load_artifact(self) -> None:
        try:
            with open(self.artifact_path, "rb") as f:
                data = pickle.load(f)
            if isinstance(data, dict) and data.get("schema") == "aerodose-ml/v1":
                self._bundle = data
        except Exception:
            self._bundle = None

    def train_all(self, registry) -> dict:
        """Train Ridge, HistGradientBoosting, and RandomForest per AeroChip chronologically."""
        if not ML_AVAILABLE:
            return {
                "ok": False,
                "available": False,
                "error": f"ML packages unavailable ({ML_IMPORT_ERROR}). Install server/requirements-ml.txt.",
            }

        chips = registry.list_chips()
        trained_at = datetime.now(config.IST_TZ).strftime("%Y-%m-%dT%H:%M:%S+05:30")
        chip_entries: dict[str, dict] = {}

        for chip in chips:
            cid = chip["aerochip_id"]
            raw = _load_chip_rows(registry, cid)
            ds = build_training_samples(raw, BIN_SECONDS)
            n = len(ds["X"])

            if n < MIN_SAMPLES:
                chip_entries[cid] = {
                    "aerochip_id": cid,
                    "ready": False,
                    "reason": (
                        f"Need at least {MIN_SAMPLES} clean 15-minute intervals "
                        f"(currently {n}, dropped {ds['dropped_outliers']} refill/spike intervals)."
                    ),
                    "sample_count": n,
                    "span_hours": ds["span_hours"],
                    "dropped_outliers": ds["dropped_outliers"],
                    "is_simulated": ds["is_simulated"],
                    "models": {},
                    "baseline": None,
                    "best_model": None,
                }
                continue

            X_arr = np.asarray(ds["X"], dtype=float)
            y_arr = np.asarray(ds["y"], dtype=float)

            # Strictly chronological 80/20 split (NEVER shuffle time series!)
            split_idx = max(8, int(n * 0.8))
            if split_idx >= n - 2:
                split_idx = n - 3
            X_train, X_test = X_arr[:split_idx], X_arr[split_idx:]
            y_train, y_test = y_arr[:split_idx], y_arr[split_idx:]

            # Baseline: constant prediction equal to training-set mean burn rate
            base_rate = float(np.mean(y_train))
            base_pred = np.full_like(y_test, base_rate)
            base_mae, base_rmse = _mae_rmse(y_test, base_pred)

            models_meta: dict[str, dict] = {}
            best_key = None
            best_mae = float("inf")

            for key in ("ridge", "hgb", "rf"):
                eval_est = _make_estimator(key)
                eval_est.fit(X_train, y_train)
                y_hat = np.clip(eval_est.predict(X_test), 0.0, MAX_PHYSICAL_RATE_KG_HR)
                mae, rmse = _mae_rmse(y_test, y_hat)

                if base_mae > 1e-6:
                    vs_base_pct = round(((mae - base_mae) / base_mae) * 100.0, 1)
                else:
                    vs_base_pct = 0.0

                # Refit on 100% of clean history for live forward forecasting
                full_est = _make_estimator(key)
                full_est.fit(X_arr, y_arr)

                models_meta[key] = {
                    "label": MODEL_LABELS[key],
                    "estimator": full_est,
                    "mae": round(mae, 3),
                    "rmse": round(rmse, 3),
                    "vs_baseline_pct": vs_base_pct,
                }
                if mae < best_mae:
                    best_mae = mae
                    best_key = key

            chip_entries[cid] = {
                "aerochip_id": cid,
                "ready": True,
                "reason": None,
                "sample_count": n,
                "train_count": int(len(y_train)),
                "test_count": int(len(y_test)),
                "span_hours": ds["span_hours"],
                "dropped_outliers": ds["dropped_outliers"],
                "is_simulated": ds["is_simulated"],
                "last_ts": int(ds["ts"][-1]),
                "recent_rates": [round(float(v), 4) for v in ds["rates_raw"][-12:]],
                "baseline": {
                    "label": "Constant Mean Baseline",
                    "rate_kg_hr": round(base_rate, 3),
                    "mae": round(base_mae, 3),
                    "rmse": round(base_rmse, 3),
                },
                "best_model": best_key,
                "models": models_meta,
            }

        bundle = {
            "schema": "aerodose-ml/v1",
            "trained_at": trained_at,
            "bin_minutes": BIN_SECONDS // 60,
            "features": FEATURE_NAMES,
            "features_pending": ["events_holidays"],
            "chips": chip_entries,
        }

        os.makedirs(os.path.dirname(self.artifact_path), exist_ok=True)
        with open(self.artifact_path, "wb") as f:
            pickle.dump(bundle, f)

        with self._lock:
            self._bundle = bundle
        return self.get_status()

    def get_status(self) -> dict:
        """Return JSON-safe training summary & per-chip metrics (strips sklearn objects)."""
        if not ML_AVAILABLE:
            return {
                "available": False,
                "trained": False,
                "error": f"ML packages unavailable ({ML_IMPORT_ERROR}).",
                "chips": {},
            }
        with self._lock:
            bundle = self._bundle
        if not bundle:
            return {
                "available": True,
                "trained": False,
                "trained_at": None,
                "bin_minutes": BIN_SECONDS // 60,
                "features": FEATURE_NAMES,
                "features_pending": ["events_holidays"],
                "chips": {},
            }

        safe_chips = {}
        for cid, entry in bundle["chips"].items():
            safe_models = {
                k: {
                    "label": v["label"],
                    "mae": v["mae"],
                    "rmse": v["rmse"],
                    "vs_baseline_pct": v["vs_baseline_pct"],
                }
                for k, v in entry["models"].items()
            }
            safe_chips[cid] = {
                k: v for k, v in entry.items() if k != "models"
            } | {"models": safe_models}

        return {
            "available": True,
            "trained": True,
            "trained_at": bundle["trained_at"],
            "bin_minutes": bundle["bin_minutes"],
            "features": bundle["features"],
            "features_pending": bundle["features_pending"],
            "chips": safe_chips,
        }

    def predict(
        self,
        aerochip_id: str,
        model_key: str = "ridge",
        horizon: str = "6h",
        latest_gross_kg: float | None = None,
        tare_weight_kg: float | None = None,
    ) -> dict:
        """Run recursive multi-step burn-rate forecasting for one AeroChip."""
        model_key = model_key if model_key in MODEL_LABELS else "ridge"
        horizon = horizon if horizon in HORIZON_HOURS else "6h"
        horizon_hrs = HORIZON_HOURS[horizon]

        if not ML_AVAILABLE:
            return {
                "available": False,
                "ready": False,
                "aerochip_id": aerochip_id,
                "model": model_key,
                "model_label": MODEL_LABELS[model_key],
                "horizon": horizon,
                "reason": "Install optional ML packages (server/requirements-ml.txt) to enable forecasting.",
            }

        with self._lock:
            bundle = self._bundle
        if not bundle or aerochip_id not in bundle["chips"]:
            return {
                "available": True,
                "ready": False,
                "aerochip_id": aerochip_id,
                "model": model_key,
                "model_label": MODEL_LABELS[model_key],
                "horizon": horizon,
                "reason": "Models have not been trained yet for this AeroChip.",
            }

        entry = bundle["chips"][aerochip_id]
        if not entry["ready"]:
            return {
                "available": True,
                "ready": False,
                "aerochip_id": aerochip_id,
                "model": model_key,
                "model_label": MODEL_LABELS[model_key],
                "horizon": horizon,
                "sample_count": entry["sample_count"],
                "is_simulated": entry["is_simulated"],
                "reason": entry["reason"],
            }

        meta = entry["models"][model_key]
        estimator = meta["estimator"]
        step_hr = BIN_SECONDS / 3600.0
        steps = max(1, int(round(horizon_hrs / step_hr)))

        # Start recursive rollout from latest known clean rates & current time rounded to bin
        hist = list(entry["recent_rates"] or [entry["baseline"]["rate_kg_hr"]])
        start_ts = (int(time.time()) // BIN_SECONDS) * BIN_SECONDS
        win_1h = max(1, int(round(3600 / BIN_SECONDS)))
        win_3h = max(2, int(round(10800 / BIN_SECONDS)))

        rem_kg = (
            max(0.0, float(latest_gross_kg) - float(tare_weight_kg))
            if (latest_gross_kg is not None and tare_weight_kg is not None)
            else None
        )
        cum_burn = 0.0
        eta_hrs: float | None = None
        raw_curve: list[dict] = []

        for s_idx in range(1, steps + 1):
            ts_next = start_ts + s_idx * BIN_SECONDS
            h_sin, h_cos, d_sin, d_cos, is_wk = _ist_time_features(ts_next)
            lag1 = hist[-1]
            r1h = sum(hist[-win_1h:]) / min(len(hist), win_1h)
            r3h = sum(hist[-win_3h:]) / min(len(hist), win_3h)
            feat = np.asarray([[h_sin, h_cos, d_sin, d_cos, is_wk, lag1, r1h, r3h]], dtype=float)
            pred_rate = float(np.clip(estimator.predict(feat)[0], 0.0, MAX_PHYSICAL_RATE_KG_HR))
            hist.append(pred_rate)
            cum_burn += pred_rate * step_hr
            if eta_hrs is None and rem_kg is not None and cum_burn >= rem_kg and pred_rate > 0.005:
                eta_hrs = s_idx * step_hr
            raw_curve.append({
                "ts": ts_next,
                "label": datetime.fromtimestamp(ts_next, tz=config.IST_TZ).strftime(
                    "%a %H:%M" if horizon_hrs >= 48 else "%H:%M"
                ),
                "rate_kg_hr": round(pred_rate, 3),
                "cum_burn_kg": round(cum_burn, 2),
            })

        # Downsample forecast curve to <= 24 points for crisp frontend sparkline rendering
        stride = max(1, math.ceil(len(raw_curve) / 24))
        forecast_points = raw_curve[::stride]
        if forecast_points and forecast_points[-1]["ts"] != raw_curve[-1]["ts"]:
            forecast_points.append(raw_curve[-1])

        avg_rate = cum_burn / horizon_hrs
        if rem_kg is None:
            eta_text = "Set tare"
        elif avg_rate <= 0.01:
            eta_text = "Idle"
        elif eta_hrs is not None:
            eta_text = _fmt_hours(eta_hrs)
        else:
            # Extrapolate modestly past horizon if cylinder still has gas at horizon end
            est_total = rem_kg / avg_rate
            eta_hrs = round(est_total, 2)
            eta_text = _fmt_hours(est_total)

        span_hours = float(entry["span_hours"])
        if span_hours >= horizon_hrs:
            confidence = "validated"
        elif span_hours >= horizon_hrs * 0.5:
            confidence = "moderate"
        else:
            confidence = "extrapolated"

        return {
            "available": True,
            "ready": True,
            "aerochip_id": aerochip_id,
            "model": model_key,
            "model_label": meta["label"],
            "best_model": entry["best_model"],
            "horizon": horizon,
            "horizon_hours": horizon_hrs,
            "horizon_confidence": confidence,
            "trained_at": bundle["trained_at"],
            "sample_count": entry["sample_count"],
            "train_count": entry["train_count"],
            "test_count": entry["test_count"],
            "span_hours": span_hours,
            "dropped_outliers": entry["dropped_outliers"],
            "is_simulated": entry["is_simulated"],
            "predicted_burn_kg": round(cum_burn, 2),
            "avg_burn_rate_kg_hr": round(avg_rate, 2),
            "remaining_lpg_kg": round(rem_kg, 2) if rem_kg is not None else None,
            "eta_hrs": round(eta_hrs, 2) if eta_hrs is not None else None,
            "eta_text": eta_text,
            "mae_kg_hr": meta["mae"],
            "rmse_kg_hr": meta["rmse"],
            "baseline_mae_kg_hr": entry["baseline"]["mae"],
            "baseline_rate_kg_hr": entry["baseline"]["rate_kg_hr"],
            "vs_baseline_pct": meta["vs_baseline_pct"],
            "features_active": FEATURE_NAMES,
            "features_pending": ["events_holidays"],
            "forecast_points": forecast_points,
        }


def main() -> None:
    """CLI entrypoint to train and benchmark all AeroDose ML models from aerodose.db."""
    parser = argparse.ArgumentParser(description="AeroDose ML Forecasting Trainer")
    parser.add_argument("--db", default=config.DB_FILE, help="Path to SQLite aerodose.db")
    parser.add_argument("--train", action="store_true", help="Train all models and save artifact")
    parser.add_argument("--status", action="store_true", help="Print current trained model summary")
    args = parser.parse_args()

    from registry import Registry

    mgr = MLForecastManager()
    if args.train or not args.status:
        reg = Registry(args.db)
        status = mgr.train_all(reg)
    else:
        status = mgr.get_status()

    if not status.get("available"):
        print(f"[ML] Unavailable: {status.get('error')}")
        return

    print(f"[ML] Trained at: {status.get('trained_at')} (bin={status.get('bin_minutes')} min)")
    print(f"[ML] Artifact  : {mgr.artifact_path}")
    for cid, entry in status.get("chips", {}).items():
        if not entry["ready"]:
            print(f"  - {cid:12s} | SKIPPED | {entry['reason']}")
            continue
        base = entry["baseline"]
        sim_tag = "SIM" if entry["is_simulated"] else "HW"
        print(
            f"  - {cid:12s} | {sim_tag} | n={entry['sample_count']} "
            f"(train={entry['train_count']}, test={entry['test_count']}) | "
            f"span={entry['span_hours']:.1f}h | baseline MAE={base['mae']:.3f} kg/h"
        )
        for key, m in entry["models"].items():
            star = " *BEST*" if key == entry["best_model"] else ""
            print(
                f"      {m['label']:18s} | MAE={m['mae']:.3f} | RMSE={m['rmse']:.3f} | "
                f"vs base={m['vs_baseline_pct']:+.1f}%{star}"
            )


if __name__ == "__main__":
    main()
