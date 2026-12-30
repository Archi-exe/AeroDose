"""
AeroDose Telemetry Server (Flask)

Simple, readable endpoints:
  - GET  /                                 -> Live AeroDose monitoring dashboard
  - GET  /registry                         -> View/edit AeroChips, Users, QR login & Start/Stop Logging
  - GET  /api/v1/csv                       -> Download ML-ready CSV
  - GET  /api/v1/dashboard                 -> Live JSON feed for dashboard
  - POST /api/v1/measurements              -> Single reading (auto-registers chip & logs while enabled!)
  - POST /api/v1/measurements/batch        -> Batch replay from 10-byte flash queue
  - POST /data                             -> Backwards-compatible legacy endpoint

Registry endpoints (all easy to inspect/edit):
  - GET    /api/v1/aerochips               -> List all registered AeroChips + QR pairing URI
  - POST   /api/v1/aerochips               -> Add a new AeroChip
  - PATCH  /api/v1/aerochips/<id>          -> Edit name, cylinder_name, tare_weight_kg, owner, key, logging_enabled
  - POST   /api/v1/aerochips/<id>/toggle-logging -> Flip logging ON/OFF
  - DELETE /api/v1/aerochips/<id>          -> Delete a test AeroChip
  - POST   /api/v1/login                   -> Simple login using (aerochip_id + chip_key)
  - GET    /api/v1/users                   -> List users
  - POST   /api/v1/users                   -> Create user
"""

from collections import deque
from datetime import datetime, timedelta, timezone
import base64
import csv
import gzip
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from flask import Flask, jsonify, make_response, redirect, request, send_file, send_from_directory
from registry import Registry

app = Flask(__name__)
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 604800
SESSION_SECRET = os.environ.get("AERODOSE_SESSION_SECRET", secrets.token_hex(32)).encode("utf-8")
SESSION_COOKIE = "aerodose_session"

COMPRESSIBLE_TYPES = (
    "text/html", "text/css", "application/javascript",
    "text/javascript", "application/json", "image/svg+xml", "text/plain",
)
_DASH_CACHE: dict[str, tuple[float, dict]] = {}
_DASH_CACHE_TTL = 1.5


def invalidate_dash_cache() -> None:
    _DASH_CACHE.clear()


@app.after_request
def optimize_http_response(resp):
    """Apply aggressive static caching, ETag support, and stdlib gzip compression."""
    path = request.path or ""
    if resp.status_code == 200:
        if path.startswith("/brand/"):
            resp.headers["Cache-Control"] = "public, max-age=604800, immutable"
        elif path.startswith("/static/"):
            resp.headers["Cache-Control"] = "public, max-age=604800, stale-while-revalidate=86400"
        elif path.startswith("/api/"):
            resp.headers.setdefault("Cache-Control", "no-store")
        else:
            resp.headers.setdefault("Cache-Control", "private, max-age=0, must-revalidate")

        accept = request.headers.get("Accept-Encoding", "")
        mime = (resp.mimetype or "").lower()
        if (
            "gzip" in accept
            and mime in COMPRESSIBLE_TYPES
            and "Content-Encoding" not in resp.headers
        ):
            resp.direct_passthrough = False
            raw = resp.get_data()
            if len(raw) >= 512:
                comp = gzip.compress(raw, compresslevel=5)
                resp.set_data(comp)
                resp.headers["Content-Encoding"] = "gzip"
                resp.headers["Content-Length"] = str(len(comp))
                vary = resp.headers.get("Vary", "")
                if "Accept-Encoding" not in vary:
                    resp.headers["Vary"] = f"{vary}, Accept-Encoding".strip(", ")
    return resp

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DASHBOARD_FILE = os.path.join(BASE_DIR, "static", "dashboard.html")
REGISTRY_FILE = os.path.join(BASE_DIR, "static", "registry.html")
PORTAL_FILE = os.path.join(BASE_DIR, "static", "portal.html")
MOBILE_APP_FILE = os.path.join(BASE_DIR, "static", "app.html")
MANIFEST_FILE = os.path.join(BASE_DIR, "static", "manifest.json")
SW_FILE = os.path.join(BASE_DIR, "static", "sw.js")
KITCHEN_FILE = os.path.join(BASE_DIR, "static", "kitchen.html")
BRAND_DIR = os.path.normpath(os.path.join(BASE_DIR, "..", "docs", "brand"))
CSV_FILE = os.path.abspath(
    os.environ.get(
        "AERODOSE_CSV",
        os.path.normpath(os.path.join(BASE_DIR, "..", "data", "aerodose_measurements.csv")),
    )
)
DB_FILE = os.path.abspath(
    os.environ.get(
        "AERODOSE_DB",
        os.path.normpath(os.path.join(BASE_DIR, "..", "data", "aerodose.db")),
    )
)

CSV_LOCK = threading.Lock()
REGISTRY = Registry(DB_FILE)

CSV_COLUMNS = [
    "received_at_utc",
    "measured_at",
    "unix_ts",
    "time_synced",
    "aerochip_id",
    "cylinder_name",
    "gross_mass_kg",
    "tare_weight_kg",
    "est_lpg_kg",
    "sample_spread_kg",
    "quality",
    "source",
    "transport",
    "rssi_dbm",
    "seq",
    "boot_count",
    "queue_depth",
    "dropped_count",
    "is_simulated",
    "day_of_week",
    "hour_float",
    "login_ok",
    "clock_drift_s",
    "clock_status",
]

SEEN_KEYS: set[tuple[str, str, str, str]] = set()
RECENT_ROWS: deque[dict] = deque(maxlen=500)
CHIP_LAST_SEEN: dict[str, dict] = {}
STATS = {
    "rows_written": 0,
    "duplicates_skipped": 0,
    "paused_skipped": 0,
    "invalid_rejected": 0,
    "replayed_count": 0,
}


def make_dedup_key(row: dict) -> tuple[str, str, str, str] | None:
    cid = str(row.get("aerochip_id") or row.get("station_id") or "").strip()
    boot = str(row.get("boot_count", "")).strip()
    seq = str(row.get("seq", "")).strip()
    measured_at = str(row.get("measured_at", "")).strip()
    if cid and measured_at:
        return (cid, boot, seq, measured_at)
    if cid and boot != "" and seq != "":
        return (cid, boot, seq, "")
    return None


def record_in_memory(row: dict, seen_epoch: float | None = None) -> None:
    RECENT_ROWS.append(row)
    if row.get("source") == "replayed":
        STATS["replayed_count"] += 1

    cid = row.get("aerochip_id", "")
    if not cid:
        return
    if seen_epoch is None:
        try:
            iso = row.get("received_at_utc", "").replace("Z", "+00:00")
            seen_epoch = datetime.fromisoformat(iso).timestamp()
        except ValueError:
            seen_epoch = time.time()

    prev = CHIP_LAST_SEEN.get(cid)
    CHIP_LAST_SEEN[cid] = {
        "row": row,
        "last_seen_epoch": seen_epoch,
        "packet_count": (prev["packet_count"] + 1) if prev else 1,
    }


def init_state() -> None:
    os.makedirs(os.path.dirname(CSV_FILE), exist_ok=True)
    if not os.path.exists(CSV_FILE) or os.path.getsize(CSV_FILE) == 0:
        with open(CSV_FILE, "w", newline="", encoding="utf-8") as f:
            csv.DictWriter(f, fieldnames=CSV_COLUMNS).writeheader()
    else:
        # If CSV has an older header (e.g. station_id -> aerochip_id), migrate cleanly
        with open(CSV_FILE, "r", newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            existing_fields = reader.fieldnames or []
            existing_rows = list(reader) if existing_fields != CSV_COLUMNS else []
        if existing_fields != CSV_COLUMNS:
            with open(CSV_FILE, "w", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
                writer.writeheader()
                for ex in existing_rows:
                    writer.writerow({
                        "received_at_utc": ex.get("received_at_utc", ""),
                        "measured_at": ex.get("measured_at", ""),
                        "unix_ts": ex.get("unix_ts", ""),
                        "time_synced": ex.get("time_synced", "0"),
                        "aerochip_id": ex.get("aerochip_id") or ex.get("station_id") or "",
                        "cylinder_name": ex.get("cylinder_name") or ex.get("cylinder_id") or "",
                        "gross_mass_kg": ex.get("gross_mass_kg", ""),
                        "tare_weight_kg": ex.get("tare_weight_kg") or ex.get("tare_mass_kg") or "",
                        "est_lpg_kg": ex.get("est_lpg_kg") or ex.get("est_lpg_mass_kg") or "",
                        "sample_spread_kg": ex.get("sample_spread_kg", ""),
                        "quality": ex.get("quality", ""),
                        "source": ex.get("source", ""),
                        "transport": ex.get("transport", ""),
                        "rssi_dbm": ex.get("rssi_dbm", ""),
                        "seq": ex.get("seq", ""),
                        "boot_count": ex.get("boot_count", ""),
                        "queue_depth": ex.get("queue_depth", ""),
                        "dropped_count": ex.get("dropped_count", ""),
                        "is_simulated": ex.get("is_simulated", "1"),
                        "day_of_week": ex.get("day_of_week", ""),
                        "hour_float": ex.get("hour_float", ""),
                        "login_ok": ex.get("login_ok", "0"),
                        "clock_drift_s": ex.get("clock_drift_s", ""),
                        "clock_status": ex.get("clock_status", "unknown"),
                    })

    # Load persistent counters, dedup keys, and recent chart history from SQLite
    persisted = REGISTRY.get_persistent_stats()
    STATS.update(persisted)
    SEEN_KEYS.update(REGISTRY.load_all_dedup_keys())
    for row in REGISTRY.load_recent_measurements(limit=500):
        RECENT_ROWS.append(row)
        cid = row.get("aerochip_id", "")
        if cid:
            try:
                seen_ep = datetime.fromisoformat(row["received_at_utc"].replace("Z", "+00:00")).timestamp()
            except ValueError:
                seen_ep = time.time()
            prev = CHIP_LAST_SEEN.get(cid)
            CHIP_LAST_SEEN[cid] = {
                "row": row,
                "last_seen_epoch": seen_ep,
                "packet_count": (prev["packet_count"] + 1) if prev else 1,
            }

    with open(CSV_FILE, "r", newline="", encoding="utf-8") as f:
        for existing in csv.DictReader(f):
            normalized = {
                **existing,
                "aerochip_id": existing.get("aerochip_id") or existing.get("station_id") or "",
            }
            key = make_dedup_key(normalized)
            if key is not None:
                SEEN_KEYS.add(key)


IST_TZ = timezone(timedelta(hours=5, minutes=30))


def parse_ml_time_features(unix_ts, time_synced) -> tuple[str, str, str]:
    """Compute ML calendar features (day_of_week, hour_float) in IST (+05:30)."""
    if not time_synced or unix_ts in (None, ""):
        return "", "", ""
    try:
        ts_int = int(unix_ts)
        dt = datetime.fromtimestamp(ts_int, tz=IST_TZ)
        hour_float = dt.hour + (dt.minute / 60.0) + (dt.second / 3600.0)
        return str(ts_int), str(dt.weekday()), f"{hour_float:.4f}"
    except (ValueError, TypeError, OSError):
        return "", "", ""


def extract_key(payload: dict) -> str | None:
    return (
        request.headers.get("X-AeroChip-Key")
        or request.headers.get("X-Device-Token")
        or payload.get("chip_key")
        or None
    )


def build_row(payload: dict, chip: dict, login_ok: bool) -> tuple[dict | None, str | None]:
    received_at = datetime.now(IST_TZ).strftime("%Y-%m-%dT%H:%M:%S+05:30")

    raw_mass = payload.get("gross_mass_kg", payload.get("weight"))
    if raw_mass is None:
        return None, "missing gross_mass_kg (or weight)"
    try:
        gross_mass = float(raw_mass)
    except (TypeError, ValueError):
        return None, "gross_mass_kg must be numeric"

    measured_at = str(payload.get("measured_at", payload.get("timestamp", ""))).strip()
    if not measured_at:
        return None, "missing measured_at (or timestamp)"

    time_synced = bool(payload["time_synced"]) if "time_synced" in payload else not measured_at.startswith("UNSYNCED_")
    unix_ts = payload.get("unix_ts")
    if unix_ts in (None, "") and time_synced:
        try:
            unix_ts = int(datetime.fromisoformat(measured_at.replace("Z", "+00:00")).timestamp())
        except ValueError:
            unix_ts = ""
    unix_ts_str, dow_str, hour_str = parse_ml_time_features(unix_ts, time_synced)

    quality = str(payload.get("quality", "OK_STABLE")).strip()
    cylinder_name = chip["cylinder_name"]
    tare = chip["tare_weight_kg"]
    tare_str = f"{tare:.2f}" if tare is not None else ""
    est_lpg_str = ""
    if tare is not None and quality in ("OK_STABLE", "OK_NOISY", "LEGACY_UNSPECIFIED"):
        est_lpg_str = f"{(gross_mass - tare):.2f}"

    def opt_fmt(val, fmt=None):
        if val is None or val == "":
            return ""
        return fmt.format(float(val)) if fmt else str(val)

    source_str = str(payload.get("source", "live"))
    clock_drift_str = ""
    clock_status = "unsynced"
    if time_synced and unix_ts_str != "":
        drift_s = int(time.time()) - int(unix_ts_str)
        clock_drift_str = str(drift_s)
        if source_str == "replayed":
            clock_status = "delayed_replay"
        elif abs(drift_s) > 30:
            clock_status = "drift_warn"
        else:
            clock_status = "ok"

    return {
        "received_at_utc": received_at,
        "measured_at": measured_at,
        "unix_ts": unix_ts_str,
        "time_synced": "1" if time_synced else "0",
        "aerochip_id": chip["aerochip_id"],
        "cylinder_name": cylinder_name,
        "gross_mass_kg": f"{gross_mass:.2f}",
        "tare_weight_kg": tare_str,
        "est_lpg_kg": est_lpg_str,
        "sample_spread_kg": opt_fmt(payload.get("sample_spread_kg"), "{:.3f}"),
        "quality": quality,
        "source": source_str,
        "transport": str(payload.get("transport", "wifi")),
        "rssi_dbm": opt_fmt(payload.get("rssi_dbm")),
        "seq": opt_fmt(payload.get("seq")),
        "boot_count": opt_fmt(payload.get("boot_count")),
        "queue_depth": opt_fmt(payload.get("queue_depth")),
        "dropped_count": opt_fmt(payload.get("dropped_count")),
        "is_simulated": "1" if bool(payload.get("is_simulated", True)) else "0",
        "day_of_week": dow_str,
        "hour_float": hour_str,
        "login_ok": "1" if login_ok else "0",
        "clock_drift_s": clock_drift_str,
        "clock_status": clock_status,
    }, None


def ingest_records(records: list[dict], aerochip_id: str, presented_key: str | None) -> tuple[dict, int]:
    chip, login_ok = REGISTRY.ensure_chip_online(aerochip_id, presented_key)

    # Always update last-seen time even if logging is paused!
    if not chip["logging_enabled"]:
        STATS["paused_skipped"] += len(records)
        REGISTRY.inc_stat("paused_skipped", len(records))
        return {
            "status": "paused",
            "aerochip_id": chip["aerochip_id"],
            "cylinder_name": chip["cylinder_name"],
            "logging_enabled": False,
            "server_unix_ts": int(time.time()),
            "saved": 0,
            "duplicates": 0,
            "errors": [],
        }, 200

    saved = 0
    duplicates = 0
    errors = []

    with CSV_LOCK:
        rows_to_write = []
        for idx, rec in enumerate(records):
            if not isinstance(rec, dict):
                errors.append({"index": idx, "error": "record must be JSON object"})
                STATS["invalid_rejected"] += 1
                REGISTRY.inc_stat("invalid_rejected", 1)
                continue

            row, err = build_row(rec, chip, login_ok)
            if err is not None:
                errors.append({"index": idx, "error": err})
                STATS["invalid_rejected"] += 1
                REGISTRY.inc_stat("invalid_rejected", 1)
                continue

            key = make_dedup_key(row)
            if key is not None and key in SEEN_KEYS:
                duplicates += 1
                STATS["duplicates_skipped"] += 1
                REGISTRY.inc_stat("duplicates_skipped", 1)
                continue

            if key is not None:
                SEEN_KEYS.add(key)
            rows_to_write.append(row)
            record_in_memory(row, seen_epoch=time.time())
            try:
                REGISTRY.store_measurement(row)
            except Exception as db_err:
                print(f"[DB] WARN: {db_err}", flush=True)
            saved += 1
            STATS["rows_written"] += 1

        if rows_to_write:
            invalidate_dash_cache()
            with open(CSV_FILE, "a", newline="", encoding="utf-8") as f:
                csv.DictWriter(f, fieldnames=CSV_COLUMNS).writerows(rows_to_write)

    return {
        "status": "ok",
        "aerochip_id": chip["aerochip_id"],
        "cylinder_name": chip["cylinder_name"],
        "logging_enabled": True,
        "login_ok": login_ok,
        "server_unix_ts": int(time.time()),
        "saved": saved,
        "duplicates": duplicates,
        "errors": errors,
    }, 200


# ============================================================ Telemetry Ingest
@app.route("/api/v1/ping", methods=["GET"])
def chip_ping():
    """Lightweight two-way heartbeat for paused AeroChips to check if logging resumed."""
    cid = request.args.get("aerochip_id", "").strip()
    if not cid:
        return jsonify({"error": "aerochip_id required"}), 400
    chip, login_ok = REGISTRY.ensure_chip_online(cid, request.headers.get("X-AeroChip-Key"))
    return jsonify({
        "status": "ok" if chip["logging_enabled"] else "paused",
        "aerochip_id": chip["aerochip_id"],
        "cylinder_name": chip["cylinder_name"],
        "logging_enabled": chip["logging_enabled"],
        "login_ok": login_ok,
        "server_unix_ts": int(time.time()),
    }), 200


@app.route("/data", methods=["POST"])
def receive_legacy():
    payload = request.get_json(silent=True) or {}
    cid = str(payload.get("aerochip_id") or payload.get("station_id") or "legacy-chip").strip()
    res, code = ingest_records([payload], cid, extract_key(payload))
    if res["errors"]:
        return jsonify({"status": "error", "details": res["errors"]}), 400
    return jsonify(res), code


@app.route("/api/v1/measurements", methods=["POST"])
def receive_single():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"status": "error", "error": "JSON object expected"}), 400
    cid = str(payload.get("aerochip_id") or payload.get("device_id") or payload.get("station_id") or "unknown-chip").strip()
    res, code = ingest_records([payload], cid, extract_key(payload))
    if res["errors"]:
        return jsonify({"status": "error", "details": res["errors"]}), 400
    print(
        f"[LIVE] {cid} | {res['status']} | login_ok={res.get('login_ok')} | "
        f"{payload.get('gross_mass_kg')} kg | {payload.get('quality')} | saved={res['saved']}",
        flush=True,
    )
    return jsonify(res), code


@app.route("/api/v1/measurements/batch", methods=["POST"])
def receive_batch():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or not isinstance(payload.get("records"), list):
        return jsonify({"status": "error", "error": "expected {\"records\": [...]}"}), 400
    records = payload["records"]
    cid = str(payload.get("aerochip_id") or payload.get("device_id") or payload.get("station_id") or "unknown-chip").strip()
    res, code = ingest_records(records, cid, extract_key(payload))
    print(
        f"[BATCH] {cid} | {res['status']} | sent={len(records)} | saved={res['saved']} dup={res['duplicates']}",
        flush=True,
    )
    return jsonify(res), code


# ============================================================ Pages & Assets
def require_owner():
    sess = read_session()
    if not sess:
        return jsonify({"error": "Not logged in"}), 401
    if sess.get("role") != "owner":
        return jsonify({"error": "Owner access required"}), 403
    return None


@app.route("/", methods=["GET"])
def root_page():
    sess = read_session()
    if sess and sess.get("role") == "owner":
        return send_file(DASHBOARD_FILE)
    return send_file(PORTAL_FILE)


@app.route("/registry", methods=["GET"])
def registry_page():
    sess = read_session()
    if not sess or sess.get("role") != "owner":
        return redirect("/")
    return send_file(REGISTRY_FILE)


@app.route("/portal", methods=["GET"])
def portal_page():
    return redirect("/")


@app.route("/kitchen", methods=["GET"])
def kitchen_page():
    return send_file(KITCHEN_FILE)


@app.route("/app", methods=["GET"])
def mobile_app_page():
    return send_file(MOBILE_APP_FILE)


@app.route("/manifest.json", methods=["GET"])
def pwa_manifest():
    return send_file(MANIFEST_FILE, mimetype="application/manifest+json")


@app.route("/sw.js", methods=["GET"])
def pwa_sw():
    resp = send_file(SW_FILE, mimetype="application/javascript")
    resp.headers["Service-Worker-Allowed"] = "/"
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.route("/api/v1/kitchen/setup", methods=["POST"])
def kitchen_setup():
    """Ensure virtual kitchen stations exist with friendly names & verified tare weights."""
    presets = [
        ("tandoor-01", "Tandoor Station", "19kg Tandoor Cyl A", 19.0, "TANDOOR-01-SIM"),
        ("fryer-02", "Fryer Station", "19kg Fryer Cyl B", 19.0, "FRYER-02-SIM"),
        ("reserve-03", "Reserve Rack", "14.2kg Backup Cyl", 15.2, "RESERVE-03-SIM"),
    ]
    owner = "vk@aerodose.local"
    for cid, cname, cyl, tare, key in presets:
        existing = REGISTRY.get_chip(cid)
        if not existing:
            REGISTRY.create_chip(
                aerochip_id=cid,
                chip_name=cname,
                chip_key=key,
                owner_email=owner,
                cylinder_name=cyl,
                tare_weight_kg=tare,
                logging_enabled=True,
            )
        else:
            REGISTRY.update_chip(cid, {
                "chip_name": cname,
                "cylinder_name": cyl,
                "tare_weight_kg": tare,
                "owner_email": owner,
            })
    return jsonify({"ok": True, "stations": [p[0] for p in presets]}), 200


# ============================================================ User Portal Auth
def sign_session(payload: dict) -> str:
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    b64 = base64.urlsafe_b64encode(raw).decode("ascii")
    sig = hmac.new(SESSION_SECRET, b64.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{b64}.{sig}"


def read_session() -> dict | None:
    token = request.cookies.get(SESSION_COOKIE, "")
    if "." not in token:
        return None
    b64, sig = token.rsplit(".", 1)
    expected = hmac.new(SESSION_SECRET, b64.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        return json.loads(base64.urlsafe_b64decode(b64.encode("ascii")).decode("utf-8"))
    except Exception:
        return None


def portal_authorized_chips(sess: dict) -> list[dict]:
    if sess.get("mode") == "user":
        return REGISTRY.list_chips_for_owner(sess.get("email", ""))
    if sess.get("mode") == "chip":
        chip = REGISTRY.get_chip(sess.get("aerochip_id", ""))
        return [chip] if chip else []
    return []


def _ols_rate(pts: list[dict]) -> dict | None:
    """
    Ordinary least squares linear regression of -mass (consumption) vs time (hours).
    Returns slope (kg/hr), r2 (linearity 0..1), se (standard error of slope), pts, dt_hr.
    """
    n = len(pts)
    if n < 3:
        return None
    t0 = int(pts[0]["unix_ts"])
    xs = [(int(r["unix_ts"]) - t0) / 3600.0 for r in pts]
    ys = [float(r["gross_mass_kg"]) for r in pts]
    dt_hr = xs[-1] - xs[0]
    if dt_hr <= 0:
        return None

    x_mean = sum(xs) / n
    y_mean = sum(ys) / n
    sxx = sum((x - x_mean) ** 2 for x in xs)
    if sxx <= 1e-9:
        return None
    sxy = sum((x - x_mean) * (y - y_mean) for x, y in zip(xs, ys))
    slope_y = sxy / sxx          # negative when consuming LPG
    rate = -slope_y              # positive kg/hr when consuming LPG
    intercept = y_mean - slope_y * x_mean

    residuals = [y - (intercept + slope_y * x) for x, y in zip(xs, ys)]
    sse = sum(e * e for e in residuals)
    sst = sum((y - y_mean) ** 2 for y in ys)
    r2 = max(0.0, 1.0 - (sse / sst)) if sst > 1e-9 else 1.0
    se = ((sse / max(1, n - 2)) / sxx) ** 0.5 if n > 2 else 0.0
    return {"pts": n, "dt_hr": dt_hr, "rate": rate, "r2": r2, "se": se}


def compute_probabilistic_prediction(rows: list[dict], tare: float | None) -> dict:
    """
    Dynamic Adaptive-Timeframe Probabilistic Depletion Forecast.

    Goal: Avoid BOTH failure modes:
      - Too wide: stale idle hours dilute a newly-active burn rate (underestimates consumption).
      - Too narrow: a handful of noisy points overreact to a brief spike (overestimates consumption).

    Method:
      1. Segment after the latest STEP_CHANGE (cylinder replacement).
      2. Evaluate candidate lookback windows: 15m, 30m, 1h, 2h, 4h, 6h, Full segment.
         Require >= 4 valid points and >= 5 minutes span.
      3. Check split-half homogeneity for each window (compare OLS slope of first half vs
         second half). A window crossing an idle->active or rate-shift boundary is marked
         non-homogeneous so old static hours don't skew the active consumption rate.
      4. Select the WIDEST homogeneous window (minimizing noise/SE without mixing regimes).
         If no window is perfectly homogeneous, prefer the narrowest valid window >= 15m
         matching the most recent active trend.
      5. Derive P10 / P50 / P90 depletion times from the 80% slope interval (z = 1.2816).
    """
    # Sort synced rows chronologically (protects against replayed/out-of-order inserts)
    ordered = sorted(
        rows,
        key=lambda r: (0 if r.get("unix_ts") else 1, int(r["unix_ts"] or 0)),
    )

    # Segment after the latest explicit STEP_CHANGE OR implicit cylinder refill (+1.5 kg jump)
    last_swap_idx = -1
    prev_mass = None
    for i, r in enumerate(ordered):
        if r.get("quality") == "STEP_CHANGE":
            last_swap_idx = i
            prev_mass = float(r["gross_mass_kg"]) if r.get("gross_mass_kg") not in (None, "") else prev_mass
            continue
        if r.get("quality") in ("OK_STABLE", "OK_NOISY") and r.get("gross_mass_kg") not in (None, ""):
            m_now = float(r["gross_mass_kg"])
            if prev_mass is not None and (m_now - prev_mass) >= 1.5:
                last_swap_idx = i - 1
            prev_mass = m_now
    seg = ordered[last_swap_idx + 1:] if last_swap_idx >= 0 else ordered

    valid = [
        r for r in seg
        if r.get("time_synced") and r.get("unix_ts") and r.get("quality") in ("OK_STABLE", "OK_NOISY")
    ]
    if len(valid) < 4:
        return {
            "ready": False,
            "window_label": "Insufficient data",
            "reason": f"Need at least 4 stable readings since the last cylinder swap (currently {len(valid)}).",
            "rate_p50": None,
            "rate_p10": None,
            "rate_p90": None,
            "r2": None,
            "se": None,
            "pts_used": len(valid),
            "dt_hr": 0.0,
            "eta_p10": "—",
            "eta_p50": "—",
            "eta_p90": "—",
            "eta_p10_hrs": None,
            "eta_p50_hrs": None,
            "eta_p90_hrs": None,
            "summary": "Collecting baseline readings…",
            "windows": [],
            "regime_trimmed": False,
        }

    latest_ts = int(valid[-1]["unix_ts"])
    latest_mass = float(valid[-1]["gross_mass_kg"])

    candidates = [
        ("15 min", 900),
        ("30 min", 1800),
        ("1 hr", 3600),
        ("2 hr", 7200),
        ("4 hr", 14400),
        ("6 hr", 21600),
        ("Full segment", None),
    ]

    window_results = []
    seen_sigs = set()
    for lbl, sec in candidates:
        pts = valid if sec is None else [r for r in valid if int(r["unix_ts"]) >= latest_ts - sec]
        if len(pts) < 4:
            continue
        sig = (int(pts[0]["unix_ts"]), int(pts[-1]["unix_ts"]), len(pts))
        if sec is None and sig in seen_sigs:
            continue
        fit = _ols_rate(pts)
        if not fit or fit["dt_hr"] < (5.0 / 60.0):
            continue
        seen_sigs.add(sig)

        # Split-half homogeneity test (detects idle -> burning or sudden rate shifts)
        homogeneous = True
        half_note = "Steady"
        if len(pts) >= 6:
            mid = len(pts) // 2
            f1 = _ols_rate(pts[:mid + 1])
            f2 = _ols_rate(pts[mid:])
            if f1 and f2 and f1["dt_hr"] >= (2.0 / 60.0) and f2["dt_hr"] >= (2.0 / 60.0):
                r1, r2_rate = max(0.0, f1["rate"]), max(0.0, f2["rate"])
                ref_max = max(r1, r2_rate)
                # Large relative divergence or idle->active jump flags a regime change
                if ref_max > 0.08 and abs(r1 - r2_rate) > max(0.08, 0.45 * ref_max):
                    homogeneous = False
                    if r2_rate > r1 * 1.6:
                        half_note = "Rate rising"
                    elif r1 > r2_rate * 1.6:
                        half_note = "Rate falling"
                    else:
                        half_note = "Shifting"

        window_results.append({
            "label": lbl,
            "pts": fit["pts"],
            "dt_hr": round(fit["dt_hr"], 2),
            "rate": fit["rate"],
            "rate_display": round(max(0.0, fit["rate"]), 3),
            "r2": round(fit["r2"], 3),
            "se": round(fit["se"], 3),
            "homogeneous": homogeneous,
            "regime_note": half_note,
            "selected": False,
        })

    if not window_results:
        return {
            "ready": False,
            "window_label": "Span < 5 min",
            "reason": "Need at least 5 minutes of synced readings to avoid acute narrow-window noise.",
            "rate_p50": None,
            "rate_p10": None,
            "rate_p90": None,
            "r2": None,
            "se": None,
            "pts_used": len(valid),
            "dt_hr": 0.0,
            "eta_p10": "—",
            "eta_p50": "—",
            "eta_p90": "—",
            "eta_p10_hrs": None,
            "eta_p50_hrs": None,
            "eta_p90_hrs": None,
            "summary": "Collecting ≥5 min span…",
            "windows": [],
            "regime_trimmed": False,
        }

    # Walk outward from the SHORTEST valid window and take the widest CONTIGUOUS homogeneous
    # prefix — NEVER jump past a non-homogeneous regime-shift boundary into stale hours!
    widest_overall = window_results[-1]
    chosen = None
    for w in window_results:
        if w["homogeneous"]:
            chosen = w
        else:
            break

    if chosen is not None:
        trimmed = chosen["label"] != widest_overall["label"]
        if trimmed:
            # Find the first boundary window that failed homogeneity for the explanation
            brk = next((w for w in window_results if not w["homogeneous"]), widest_overall)
            reason = (
                f"Auto-selected {chosen['label']} ({chosen['pts']} pts, {chosen['dt_hr']:.1f}h) — "
                f"stopped before {brk['label']} because consumption shifted ({brk['regime_note'].lower()})."
            )
        else:
            reason = (
                f"Auto-selected {chosen['label']} ({chosen['pts']} pts, {chosen['dt_hr']:.1f}h) — "
                f"trend is statistically steady across the full lookback (R²={chosen['r2']:.2f})."
            )
    else:
        # Even shortest window shows shifting rates: pick shortest window with >= 6 pts (or shortest)
        chosen = next((w for w in window_results if w["pts"] >= 6), window_results[0])
        trimmed = True
        reason = (
            f"Recent consumption is shifting — using {chosen['label']} "
            f"({chosen['pts']} pts) to track the current regime without over-reacting to single spikes."
        )

    chosen["selected"] = True
    rate_p50 = max(0.0, chosen["rate"])

    # Clean up windows payload for JSON response
    clean_windows = [
        {
            "label": w["label"],
            "pts": w["pts"],
            "dt_hr": w["dt_hr"],
            "rate_kg_hr": w["rate_display"],
            "r2": w["r2"],
            "se": w["se"],
            "homogeneous": w["homogeneous"],
            "regime_note": w["regime_note"],
            "selected": w["selected"],
        }
        for w in window_results
    ]

    if rate_p50 <= 0.01:
        return {
            "ready": True,
            "window_label": chosen["label"],
            "reason": reason,
            "rate_p50": 0.0,
            "rate_p10": 0.0,
            "rate_p90": 0.0,
            "r2": chosen["r2"],
            "se": chosen["se"],
            "pts_used": chosen["pts"],
            "dt_hr": chosen["dt_hr"],
            "eta_p10": "Idle",
            "eta_p50": "Idle",
            "eta_p90": "Idle",
            "eta_p10_hrs": None,
            "eta_p50_hrs": None,
            "eta_p90_hrs": None,
            "summary": "Idle / minimal recent burn",
            "windows": clean_windows,
            "regime_trimmed": trimmed,
        }

    # 80% central confidence interval (P10 to P90, z = 1.2816) combining SE_slope & safety floor
    margin = max(rate_p50 * 0.14, min(rate_p50 * 0.70, 1.2816 * max(chosen["se"], rate_p50 * 0.08)))
    rate_fast = rate_p50 + margin
    rate_slow = max(0.015, rate_p50 * 0.30, rate_p50 - margin)

    if tare is None:
        return {
            "ready": True,
            "window_label": chosen["label"],
            "reason": reason,
            "rate_p50": round(rate_p50, 2),
            "rate_p10": round(rate_fast, 2),
            "rate_p90": round(rate_slow, 2),
            "r2": chosen["r2"],
            "se": chosen["se"],
            "pts_used": chosen["pts"],
            "dt_hr": chosen["dt_hr"],
            "eta_p10": "Set tare",
            "eta_p50": "Set tare",
            "eta_p90": "Set tare",
            "eta_p10_hrs": None,
            "eta_p50_hrs": None,
            "eta_p90_hrs": None,
            "summary": f"~{rate_p50:.2f} kg/hr (set tare for time left)",
            "windows": clean_windows,
            "regime_trimmed": trimmed,
        }

    rem = max(0.0, latest_mass - tare)
    h_p10 = rem / rate_fast
    h_p50 = rem / rate_p50
    h_p90 = rem / rate_slow

    def fmt_hrs(h: float) -> str:
        if h >= 48:
            return f"{h / 24.0:.1f} d"
        return f"{h:.1f} h"

    return {
        "ready": True,
        "window_label": chosen["label"],
        "reason": reason,
        "rate_p50": round(rate_p50, 2),
        "rate_p10": round(rate_fast, 2),
        "rate_p90": round(rate_slow, 2),
        "r2": chosen["r2"],
        "se": chosen["se"],
        "pts_used": chosen["pts"],
        "dt_hr": chosen["dt_hr"],
        "eta_p10": fmt_hrs(h_p10),
        "eta_p50": fmt_hrs(h_p50),
        "eta_p90": fmt_hrs(h_p90),
        "eta_p10_hrs": round(h_p10, 2),
        "eta_p50_hrs": round(h_p50, 2),
        "eta_p90_hrs": round(h_p90, 2),
        "summary": f"~{fmt_hrs(h_p10)} – {fmt_hrs(h_p90)} left",
        "windows": clean_windows,
        "regime_trimmed": trimmed,
    }


@app.route("/api/v1/portal/login", methods=["POST"])
def portal_login():
    p = request.get_json(silent=True) or {}
    mode = p.get("mode", "auto")
    sess = None
    display = {}

    # Option A: User initials / email + password (owner or customer)
    if mode in ("user", "auto") and (p.get("identifier") or p.get("email") or p.get("initials")):
        ident = p.get("identifier") or p.get("email") or p.get("initials") or ""
        user = REGISTRY.verify_user_login(ident, p.get("password", ""))
        if user:
            role = user.get("role", "customer")
            sess = {"mode": "user", "role": role, "email": user["email"], "name": user["name"], "initials": user["initials"]}
            display = dict(sess)

    # Option B: Direct AeroChip ID + Key (customer QR / chip login)
    if sess is None and mode in ("chip", "auto") and p.get("aerochip_id") and p.get("chip_key"):
        chip = REGISTRY.verify_chip_login(p.get("aerochip_id", ""), p.get("chip_key", ""))
        if chip:
            sess = {"mode": "chip", "role": "chip", "aerochip_id": chip["aerochip_id"]}
            display = {"mode": "chip", "role": "chip", "aerochip_id": chip["aerochip_id"], "name": chip["chip_name"]}

    if not sess:
        return jsonify({"ok": False, "error": "Invalid credentials. Check your initials/password or QR link."}), 401

    resp = make_response(jsonify({"ok": True, "role": sess["role"], "session": display}), 200)
    resp.set_cookie(SESSION_COOKIE, sign_session(sess), httponly=True, samesite="Lax", max_age=86400 * 7)
    return resp


@app.route("/api/v1/portal/logout", methods=["POST"])
def portal_logout():
    resp = make_response(jsonify({"ok": True}), 200)
    resp.delete_cookie(SESSION_COOKIE)
    return resp


@app.route("/api/v1/portal/data", methods=["GET"])
def portal_data():
    sess = read_session()
    if not sess:
        return jsonify({"authenticated": False}), 401

    chips = portal_authorized_chips(sess)
    removed_chips = REGISTRY.list_removed_chips_for_owner(sess.get("email", "")) if sess.get("mode") == "user" else []
    now_epoch = time.time()
    out_chips = []
    for c in chips:
        cid = c["aerochip_id"]
        rows = REGISTRY.get_recent_measurements(cid, limit=120)
        info = CHIP_LAST_SEEN.get(cid)
        age = max(0, int(now_epoch - info["last_seen_epoch"])) if info else None

        if not c["logging_enabled"]:
            status = "PAUSED"
        elif age is not None and age <= 15:
            status = "ONLINE"
        elif age is not None and age <= 45:
            status = "STALE"
        else:
            status = "OFFLINE"

        latest_gross = float(rows[-1]["gross_mass_kg"]) if rows else None
        tare = c["tare_weight_kg"]
        est_lpg = round(max(0.0, latest_gross - tare), 2) if (latest_gross is not None and tare is not None) else None
        prob = compute_probabilistic_prediction(rows, tare)

        out_chips.append({
            "aerochip_id": cid,
            "chip_name": c["chip_name"],
            "cylinder_name": c["cylinder_name"],
            "tare_weight_kg": tare,
            "logging_enabled": c["logging_enabled"],
            "status": status,
            "seconds_since_seen": age,
            "latest_gross_kg": latest_gross,
            "est_lpg_kg": est_lpg,
            "burn_rate_kg_hr": prob["rate_p50"],
            "eta_text": prob["summary"],
            "probabilistic": prob,
            "history": rows,
        })

    return jsonify({
        "authenticated": True,
        "session": sess,
        "chips": out_chips,
        "removed_chips": removed_chips,
    }), 200


@app.route("/api/v1/portal/chips/add", methods=["POST"])
def portal_add_chip():
    sess = read_session()
    if not sess or sess.get("mode") != "user":
        return jsonify({"error": "User account login required to add AeroDoses"}), 401
    p = request.get_json(silent=True) or {}
    chip = REGISTRY.verify_chip_login(p.get("aerochip_id", ""), p.get("chip_key", ""))
    if not chip:
        return jsonify({"error": "Invalid AeroChip ID or Key"}), 401
    updated = REGISTRY.update_chip(chip["aerochip_id"], {
        "owner_email": sess["email"],
        "chip_name": p.get("chip_name") or chip["chip_name"],
        "removed_at": None,
        "undo_until": None,
        "previous_owner_email": "",
    })
    invalidate_dash_cache()
    return jsonify({"ok": True, "chip": updated}), 200


@app.route("/api/v1/portal/chips/<aerochip_id>/remove", methods=["POST"])
def portal_remove_chip(aerochip_id: str):
    sess = read_session()
    if not sess or sess.get("mode") != "user":
        return jsonify({"error": "User account login required"}), 401
    try:
        res = REGISTRY.soft_remove_chip_from_owner(aerochip_id, sess["email"], undo_days=7)
        invalidate_dash_cache()
        return jsonify({"ok": True, "removed": res}), 200
    except ValueError as e:
        return jsonify({"error": str(e)}), 400


@app.route("/api/v1/portal/chips/<aerochip_id>/undo-remove", methods=["POST"])
def portal_undo_remove(aerochip_id: str):
    sess = read_session()
    if not sess or sess.get("mode") != "user":
        return jsonify({"error": "User account login required"}), 401
    try:
        res = REGISTRY.undo_remove_chip(aerochip_id, sess["email"])
        invalidate_dash_cache()
        return jsonify({"ok": True, "restored": res}), 200
    except ValueError as e:
        return jsonify({"error": str(e)}), 400


@app.route("/api/v1/portal/change-password", methods=["POST"])
def portal_change_password():
    sess = read_session()
    if not sess or sess.get("mode") != "user":
        return jsonify({"error": "User account login required"}), 401
    p = request.get_json(silent=True) or {}
    try:
        REGISTRY.change_user_password(
            sess["email"],
            p.get("current_password", ""),
            p.get("new_password", ""),
        )
        return jsonify({"ok": True}), 200
    except ValueError as e:
        return jsonify({"error": str(e)}), 400


@app.route("/api/v1/portal/forgot-password", methods=["POST"])
def portal_forgot_password():
    p = request.get_json(silent=True) or {}
    ident = str(p.get("identifier") or p.get("email") or p.get("initials") or "").strip()
    if not ident:
        return jsonify({"ok": False, "error": "Enter your initials, name, or email address."}), 400
    try:
        reset = REGISTRY.create_password_reset(ident, ttl_minutes=15)
        # Mask email for clean UI feedback (e.g. v*@aerodose.local)
        local, _, domain = reset["email"].partition("@")
        masked = f"{local[:1]}{'*' * max(1, min(4, len(local) - 1))}@{domain}" if domain else reset["email"]
        print(
            f"[AUTH] Password reset code generated for {reset['email']} ({reset['initials']}): "
            f"{reset['code']} (expires {reset['expires_at']})",
            flush=True,
        )
        # Production hook: send `reset['code']` via SMTP/email provider instead of returning demo_code.
        return jsonify({
            "ok": True,
            "delivery": "local_demo",
            "masked_email": masked,
            "initials": reset["initials"],
            "expires_at": reset["expires_at"],
            "ttl_minutes": reset["ttl_minutes"],
            "demo_code": reset["code"],
            "note": "Local demo mode (no SMTP server attached): use the 6-digit code shown below.",
        }), 200
    except ValueError as e:
        return jsonify({"ok": False, "error": str(e)}), 404


@app.route("/api/v1/portal/reset-password", methods=["POST"])
def portal_reset_password():
    p = request.get_json(silent=True) or {}
    ident = str(p.get("identifier") or p.get("email") or p.get("initials") or "").strip()
    code = str(p.get("code") or "").strip()
    new_pw = str(p.get("new_password") or "")
    try:
        user = REGISTRY.reset_password_with_code(ident, code, new_pw)
        print(f"[AUTH] Password reset completed for {user['email']} ({user['initials']})", flush=True)
        return jsonify({"ok": True, "user": user}), 200
    except ValueError as e:
        return jsonify({"ok": False, "error": str(e)}), 400


@app.route("/api/v1/portal/chips/<aerochip_id>/toggle-logging", methods=["POST"])
def portal_toggle_logging(aerochip_id: str):
    sess = read_session()
    if not sess:
        return jsonify({"error": "Not logged in"}), 401
    allowed = {c["aerochip_id"]: c for c in portal_authorized_chips(sess)}
    if aerochip_id not in allowed:
        return jsonify({"error": "Not authorized for this AeroChip"}), 403
    chip = allowed[aerochip_id]
    updated = REGISTRY.update_chip(aerochip_id, {"logging_enabled": not chip["logging_enabled"]})
    invalidate_dash_cache()
    return jsonify({"aerochip_id": aerochip_id, "logging_enabled": updated["logging_enabled"]}), 200


@app.route("/api/v1/portal/chips/<aerochip_id>/swap-cylinder", methods=["POST"])
def portal_swap_cylinder(aerochip_id: str):
    sess = read_session()
    if not sess:
        return jsonify({"error": "Not logged in"}), 401
    allowed = {c["aerochip_id"]: c for c in portal_authorized_chips(sess)}
    if aerochip_id not in allowed:
        return jsonify({"error": "Not authorized for this AeroChip"}), 403
    p = request.get_json(silent=True) or {}
    updated = REGISTRY.update_chip(aerochip_id, {
        "cylinder_name": p.get("cylinder_name", "New Cylinder"),
        "tare_weight_kg": p.get("tare_weight_kg"),
    })
    invalidate_dash_cache()
    return jsonify({
        "aerochip_id": aerochip_id,
        "cylinder_name": updated["cylinder_name"],
        "tare_weight_kg": updated["tare_weight_kg"],
    }), 200


@app.route("/brand/<path:filename>", methods=["GET"])
def brand_asset(filename: str):
    return send_from_directory(BRAND_DIR, filename, conditional=True, max_age=604800)


# ============================================================ Registry API (Owner only)
@app.route("/api/v1/aerochips", methods=["GET"])
def list_aerochips():
    err = require_owner()
    if err: return err
    return jsonify({"aerochips": REGISTRY.list_chips()}), 200


@app.route("/api/v1/aerochips", methods=["POST"])
def create_aerochip():
    err = require_owner()
    if err: return err
    p = request.get_json(silent=True) or {}
    try:
        tare = float(p["tare_weight_kg"]) if p.get("tare_weight_kg") not in (None, "") else None
        chip = REGISTRY.create_chip(
            aerochip_id=p.get("aerochip_id", ""),
            chip_name=p.get("chip_name", ""),
            chip_key=p.get("chip_key", ""),
            owner_email=p.get("owner_email", ""),
            cylinder_name=p.get("cylinder_name", "Unassigned Cylinder"),
            tare_weight_kg=tare,
            logging_enabled=bool(p.get("logging_enabled", True)),
        )
        invalidate_dash_cache()
        return jsonify(chip), 201
    except ValueError as e:
        return jsonify({"error": str(e)}), 400


@app.route("/api/v1/aerochips/<aerochip_id>", methods=["PATCH"])
def update_aerochip(aerochip_id: str):
    err = require_owner()
    if err: return err
    p = request.get_json(silent=True) or {}
    try:
        updated = REGISTRY.update_chip(aerochip_id, p)
        invalidate_dash_cache()
        return jsonify(updated), 200
    except ValueError as e:
        return jsonify({"error": str(e)}), 400


@app.route("/api/v1/aerochips/<aerochip_id>/toggle-logging", methods=["POST"])
def toggle_logging(aerochip_id: str):
    err = require_owner()
    if err: return err
    chip = REGISTRY.get_chip(aerochip_id)
    if not chip:
        return jsonify({"error": f"Unknown AeroChip '{aerochip_id}'"}), 404
    updated = REGISTRY.update_chip(aerochip_id, {"logging_enabled": not chip["logging_enabled"]})
    invalidate_dash_cache()
    print(f"[LOGGING] {aerochip_id} -> {'ON' if updated['logging_enabled'] else 'PAUSED'}", flush=True)
    return jsonify(updated), 200


@app.route("/api/v1/aerochips/<aerochip_id>", methods=["DELETE"])
def delete_aerochip(aerochip_id: str):
    err = require_owner()
    if err: return err
    try:
        REGISTRY.delete_chip(aerochip_id)
        with CSV_LOCK:
            CHIP_LAST_SEEN.pop(aerochip_id, None)
        invalidate_dash_cache()
        return jsonify({"deleted": aerochip_id}), 200
    except ValueError as e:
        return jsonify({"error": str(e)}), 404


@app.route("/api/v1/login", methods=["POST"])
def chip_login():
    p = request.get_json(silent=True) or {}
    chip = REGISTRY.verify_chip_login(p.get("aerochip_id", ""), p.get("chip_key", ""))
    if not chip:
        return jsonify({"ok": False, "error": "Wrong aerochip_id or chip_key"}), 401
    return jsonify({"ok": True, "aerochip": chip}), 200


@app.route("/api/v1/users", methods=["GET"])
def list_users():
    err = require_owner()
    if err: return err
    return jsonify({"users": REGISTRY.list_users()}), 200


@app.route("/api/v1/users", methods=["POST"])
def create_user():
    err = require_owner()
    if err: return err
    p = request.get_json(silent=True) or {}
    try:
        return jsonify(REGISTRY.create_user(
            p.get("name", ""),
            p.get("email", ""),
            p.get("password", ""),
            p.get("initials", ""),
            p.get("role", "customer"),
        )), 201
    except ValueError as e:
        return jsonify({"error": str(e)}), 400


# ============================================================ Dashboard & Export (Owner only)
@app.route("/api/v1/dashboard", methods=["GET"])
def dashboard_data():
    err = require_owner()
    if err: return err
    chip_filter = request.args.get("aerochip_id", "").strip()
    try:
        limit = max(1, min(500, int(request.args.get("limit", "120"))))
    except ValueError:
        limit = 120

    now_epoch = time.time()
    cache_key = f"{chip_filter}|{limit}"
    cached = _DASH_CACHE.get(cache_key)
    if cached and (now_epoch - cached[0]) < _DASH_CACHE_TTL:
        return jsonify(cached[1]), 200

    all_chips = {c["aerochip_id"]: c for c in REGISTRY.list_chips()}
    all_users = REGISTRY.list_users()
    users_by_email = {u["email"].lower(): u for u in all_users}
    db_counts = REGISTRY.get_chip_measurement_counts()

    with CSV_LOCK:
        all_rows = list(RECENT_ROWS)
        rows = [r for r in all_rows if r.get("aerochip_id") == chip_filter] if chip_filter else all_rows
        series = rows[-limit:]
        recent_events = list(reversed(rows[-30:]))

        # Clock verification summary across recent packets
        clock_health = {"ok": 0, "drift_warn": 0, "delayed_replay": 0, "unsynced": 0, "unknown": 0}
        for r in all_rows:
            cst = r.get("clock_status") or "unknown"
            if cst not in clock_health:
                cst = "unknown"
            clock_health[cst] += 1

        stations = []
        ids = sorted(set(all_chips.keys()) | set(CHIP_LAST_SEEN.keys()))
        for cid in ids:
            chip = all_chips.get(cid)
            info = CHIP_LAST_SEEN.get(cid)
            r = info["row"] if info else {}
            age = max(0, int(now_epoch - info["last_seen_epoch"])) if info else 999999
            logging_on = chip["logging_enabled"] if chip else True
            if not logging_on:
                st = "PAUSED"
            elif age <= 15:
                st = "ONLINE"
            elif age <= 45:
                st = "STALE"
            else:
                st = "OFFLINE"

            tare = chip["tare_weight_kg"] if chip else None
            gross_str = r.get("gross_mass_kg", "0.00") if info else ""
            est_lpg = ""
            est_lpg_num = None
            if info and tare is not None:
                try:
                    est_lpg_num = max(0.0, float(gross_str) - tare)
                    est_lpg = f"{est_lpg_num:.2f}"
                except ValueError:
                    pass

            owner_email = (chip["owner_email"] if chip else "").lower()
            owner_obj = users_by_email.get(owner_email) if owner_email else None

            # Quick probabilistic snapshot for owner insights
            chip_hist = REGISTRY.get_recent_measurements(cid, limit=80)
            prob = compute_probabilistic_prediction(chip_hist, tare)

            stations.append({
                "aerochip_id": cid,
                "chip_name": chip["chip_name"] if chip else cid,
                "cylinder_name": chip["cylinder_name"] if chip else r.get("cylinder_name", "Unassigned Cylinder"),
                "owner_email": owner_email,
                "owner_name": owner_obj["name"] if owner_obj else "",
                "owner_initials": owner_obj["initials"] if owner_obj else "",
                "owner_role": owner_obj["role"] if owner_obj else "",
                "chip_key": chip["chip_key"] if chip else "",
                "qr_uri": chip["qr_uri"] if chip else "",
                "logging_enabled": logging_on,
                "gross_mass_kg": gross_str or "0.00",
                "tare_weight_kg": f"{tare:.2f}" if tare is not None else "",
                "est_lpg_kg": est_lpg,
                "est_lpg_num": round(est_lpg_num, 2) if est_lpg_num is not None else None,
                "burn_rate_kg_hr": prob["rate_p50"],
                "eta_p50": prob["eta_p50"],
                "eta_p50_hrs": prob["eta_p50_hrs"],
                "eta_text": prob["summary"],
                "probabilistic": prob,
                "quality": r.get("quality", ""),
                "clock_status": r.get("clock_status", "unknown"),
                "clock_drift_s": r.get("clock_drift_s", ""),
                "rssi_dbm": r.get("rssi_dbm", ""),
                "boot_count": r.get("boot_count", ""),
                "queue_depth": r.get("queue_depth", "0"),
                "dropped_count": r.get("dropped_count", "0"),
                "login_ok": r.get("login_ok", "0") == "1",
                "packet_count": db_counts.get(cid, info["packet_count"] if info else 0),
                "seconds_since_seen": age if info else None,
                "last_seen_at": chip["last_seen_at"] if chip else None,
                "status": st,
            })

        # Bidirectional AeroUser <-> AeroDose linkage view
        user_links = []
        for u in all_users:
            em = u["email"].lower()
            linked = [s for s in stations if s["owner_email"] == em]
            lpg_vals = [s["est_lpg_num"] for s in linked if s["est_lpg_num"] is not None]
            total_lpg = round(sum(lpg_vals), 2) if lpg_vals else None
            total_burn = round(sum((s["burn_rate_kg_hr"] or 0.0) for s in linked), 2)
            soonest = sorted(
                [s for s in linked if s["eta_p50_hrs"] is not None],
                key=lambda x: x["eta_p50_hrs"],
            )
            user_links.append({
                "user_id": u["user_id"],
                "name": u["name"],
                "initials": u["initials"],
                "email": u["email"],
                "role": u["role"],
                "created_at": u["created_at"],
                "chip_count": len(linked),
                "online_count": sum(1 for s in linked if s["status"] == "ONLINE"),
                "paused_count": sum(1 for s in linked if s["status"] == "PAUSED"),
                "offline_count": sum(1 for s in linked if s["status"] in ("OFFLINE", "STALE")),
                "total_lpg_kg": total_lpg,
                "combined_burn_kg_hr": total_burn,
                "total_packets": sum(s["packet_count"] for s in linked),
                "soonest_empty": soonest[0]["eta_p50"] if soonest else "—",
                "soonest_chip": soonest[0]["chip_name"] if soonest else "",
                "linked_chips": [
                    {
                        "aerochip_id": s["aerochip_id"],
                        "chip_name": s["chip_name"],
                        "cylinder_name": s["cylinder_name"],
                        "status": s["status"],
                        "est_lpg_kg": s["est_lpg_kg"],
                        "eta_p50": s["eta_p50"],
                        "burn_rate_kg_hr": s["burn_rate_kg_hr"],
                        "packet_count": s["packet_count"],
                    }
                    for s in linked
                ],
            })

        unassigned = [s for s in stations if not s["owner_email"]]

        # Plain-English operational insights (honest prototype scope — zero leak-detection claims)
        insights = []
        active_etas = sorted(
            [s for s in stations if s["eta_p50_hrs"] is not None],
            key=lambda x: x["eta_p50_hrs"],
        )
        if active_etas:
            top = active_etas[0]
            sev = "warn" if top["eta_p50_hrs"] < 12 else "cyan"
            insights.append({
                "level": sev,
                "title": f"Soonest empty cylinder: {top['chip_name']}",
                "detail": f"Projected P50 remaining is {top['eta_p50']} ({top['cylinder_name']}, {top['owner_name'] or 'Unassigned'}).",
            })
        no_tare = [s["chip_name"] for s in stations if s["tare_weight_kg"] == ""]
        if no_tare:
            insights.append({
                "level": "warn",
                "title": f"{len(no_tare)} chip(s) missing tare weight",
                "detail": f"Set empty cylinder tare for {', '.join(no_tare[:4])} to unlock remaining LPG % and depletion ETA.",
            })
        if unassigned:
            insights.append({
                "level": "orange",
                "title": f"{len(unassigned)} unassigned AeroDose(s)",
                "detail": f"Link {', '.join(s['aerochip_id'] for s in unassigned[:4])} to an AeroUser under Users & Links.",
            })
        paused_list = [s["chip_name"] for s in stations if s["status"] == "PAUSED"]
        if paused_list:
            insights.append({
                "level": "warn",
                "title": f"{len(paused_list)} chip(s) paused",
                "detail": f"Logging is intentionally paused for {', '.join(paused_list[:4])}. Resume anytime.",
            })
        if clock_health["drift_warn"] > 0:
            insights.append({
                "level": "orange",
                "title": f"{clock_health['drift_warn']} reading(s) flagged with clock drift",
                "detail": "Device timestamps differed from server arrival by >30 seconds on non-replayed packets.",
            })
        if STATS["replayed_count"] > 0:
            insights.append({
                "level": "ok",
                "title": f"{STATS['replayed_count']} outage readings recovered",
                "detail": "Offline flash ring replay delivered queued records idempotently with zero duplicates written.",
            })
        if not insights:
            insights.append({
                "level": "ok",
                "title": "All registered AeroDoses look healthy",
                "detail": "No unassigned chips, missing tare weights, or clock drift warnings detected.",
            })

        payload = {
            "csv_file": CSV_FILE,
            "db_file": DB_FILE,
            "stats": dict(STATS),
            "clock_health": clock_health,
            "stations": stations,
            "users": user_links,
            "unassigned_chips": [s["aerochip_id"] for s in unassigned],
            "insights": insights,
            "series": series,
            "recent_events": recent_events,
        }
        _DASH_CACHE[cache_key] = (now_epoch, payload)
        return jsonify(payload), 200


@app.route("/api/v1/settings/font-theme", methods=["GET"])
def get_font_theme():
    allowed = ("editorial", "newsroom", "studio", "atelier", "classic")
    val = REGISTRY.get_setting("font_theme", "editorial")
    if val not in allowed:
        val = "editorial"
    return jsonify({"font_theme": val}), 200


@app.route("/api/v1/settings/font-theme", methods=["POST"])
def set_font_theme():
    err = require_owner()
    if err:
        return err
    allowed = ("editorial", "newsroom", "studio", "atelier", "classic")
    p = request.get_json(silent=True) or {}
    val = str(p.get("font_theme", "")).strip().lower()
    if val not in allowed:
        return jsonify({"error": f"font_theme must be one of {', '.join(allowed)}"}), 400
    REGISTRY.set_setting("font_theme", val)
    return jsonify({"ok": True, "font_theme": val}), 200


@app.route("/api/v1/calendar/days", methods=["GET"])
def calendar_days():
    """Return per-date reading counts (GitHub/LeetCode-style heatmap) for authorized chips."""
    sess = read_session()
    if not sess:
        return jsonify({"error": "Not logged in"}), 401
    chip_id = request.args.get("aerochip_id", "").strip()
    try:
        tz_offset = max(-720, min(840, int(request.args.get("tz_offset", "330"))))
    except ValueError:
        tz_offset = 330

    if sess.get("role") == "owner":
        ids = [chip_id] if chip_id else None
    else:
        allowed = [c["aerochip_id"] for c in portal_authorized_chips(sess)]
        if chip_id:
            if chip_id not in allowed:
                return jsonify({"error": "Not authorized for this AeroChip"}), 403
            ids = [chip_id]
        else:
            ids = allowed

    return jsonify(REGISTRY.get_activity_calendar(ids, tz_offset_min=tz_offset)), 200


@app.route("/api/v1/calendar/readings", methods=["GET"])
def calendar_readings():
    """Return chronological readings strictly for a single YYYY-MM-DD date."""
    sess = read_session()
    if not sess:
        return jsonify({"error": "Not logged in"}), 401
    date_str = request.args.get("date", "").strip()
    chip_id = request.args.get("aerochip_id", "").strip()
    try:
        tz_offset = max(-720, min(840, int(request.args.get("tz_offset", "330"))))
    except ValueError:
        tz_offset = 330

    if sess.get("role") == "owner":
        ids = [chip_id] if chip_id else None
    else:
        allowed = [c["aerochip_id"] for c in portal_authorized_chips(sess)]
        if chip_id:
            if chip_id not in allowed:
                return jsonify({"error": "Not authorized for this AeroChip"}), 403
            ids = [chip_id]
        else:
            ids = allowed

    try:
        rows = REGISTRY.get_measurements_for_date(ids, date_str, tz_offset_min=tz_offset)
        return jsonify({"date": date_str, "aerochip_id": chip_id or "all", "count": len(rows), "readings": rows}), 200
    except ValueError as e:
        return jsonify({"error": str(e)}), 400


@app.route("/api/v1/status", methods=["GET"])
def status():
    return jsonify({
        "service": "aerodose-flask-ingest",
        "csv_file": CSV_FILE,
        "db_file": DB_FILE,
        **STATS,
    }), 200


@app.route("/api/v1/csv", methods=["GET"])
def download_csv():
    err = require_owner()
    if err: return err
    if not os.path.exists(CSV_FILE):
        return jsonify({"error": "CSV not created yet"}), 404
    return send_file(CSV_FILE, mimetype="text/csv", as_attachment=True)


init_state()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    print(f"AeroDose server listening on http://0.0.0.0:{port}", flush=True)
    print(f"  Dashboard : http://127.0.0.1:{port}/", flush=True)
    print(f"  Registry  : http://127.0.0.1:{port}/registry", flush=True)
    print(f"  Database  : {DB_FILE}", flush=True)
    print(f"  ML CSV    : {CSV_FILE}", flush=True)
    app.run(host="0.0.0.0", port=port)
