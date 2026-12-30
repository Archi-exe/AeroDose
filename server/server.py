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
from datetime import datetime, timezone
import csv
import os
import threading
import time
from flask import Flask, jsonify, request, send_file, send_from_directory
from registry import Registry

app = Flask(__name__)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DASHBOARD_FILE = os.path.join(BASE_DIR, "static", "dashboard.html")
REGISTRY_FILE = os.path.join(BASE_DIR, "static", "registry.html")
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
    if cid and boot != "" and seq != "":
        return (cid, boot, seq, "")
    if cid and measured_at:
        return (cid, "", "", measured_at)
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


def init_csv() -> None:
    os.makedirs(os.path.dirname(CSV_FILE), exist_ok=True)
    if not os.path.exists(CSV_FILE) or os.path.getsize(CSV_FILE) == 0:
        with open(CSV_FILE, "w", newline="", encoding="utf-8") as f:
            csv.DictWriter(f, fieldnames=CSV_COLUMNS).writeheader()
        return

    with open(CSV_FILE, "r", newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for existing in reader:
            # Support reading older rows seamlessly
            normalized = {
                **existing,
                "aerochip_id": existing.get("aerochip_id") or existing.get("station_id") or "",
                "cylinder_name": existing.get("cylinder_name") or existing.get("cylinder_id") or "",
                "tare_weight_kg": existing.get("tare_weight_kg") or existing.get("tare_mass_kg") or "",
                "est_lpg_kg": existing.get("est_lpg_kg") or existing.get("est_lpg_mass_kg") or "",
                "login_ok": existing.get("login_ok") or "0",
            }
            STATS["rows_written"] += 1
            key = make_dedup_key(normalized)
            if key is not None:
                SEEN_KEYS.add(key)
            record_in_memory(normalized)


def parse_ml_time_features(unix_ts, time_synced) -> tuple[str, str, str]:
    if not time_synced or unix_ts in (None, ""):
        return "", "", ""
    try:
        ts_int = int(unix_ts)
        dt = datetime.fromtimestamp(ts_int, tz=timezone.utc)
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
    received_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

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
        "source": str(payload.get("source", "live")),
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
    }, None


def ingest_records(records: list[dict], aerochip_id: str, presented_key: str | None) -> tuple[dict, int]:
    chip, login_ok = REGISTRY.ensure_chip_online(aerochip_id, presented_key)

    # Always update last-seen time in memory even if logging is paused!
    if not chip["logging_enabled"]:
        STATS["paused_skipped"] += len(records)
        return {
            "status": "paused",
            "aerochip_id": chip["aerochip_id"],
            "logging_enabled": False,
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
                continue

            row, err = build_row(rec, chip, login_ok)
            if err is not None:
                errors.append({"index": idx, "error": err})
                STATS["invalid_rejected"] += 1
                continue

            key = make_dedup_key(row)
            if key is not None and key in SEEN_KEYS:
                duplicates += 1
                STATS["duplicates_skipped"] += 1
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
            with open(CSV_FILE, "a", newline="", encoding="utf-8") as f:
                csv.DictWriter(f, fieldnames=CSV_COLUMNS).writerows(rows_to_write)

    return {
        "status": "ok",
        "aerochip_id": chip["aerochip_id"],
        "logging_enabled": True,
        "login_ok": login_ok,
        "saved": saved,
        "duplicates": duplicates,
        "errors": errors,
    }, 200


# ============================================================ Telemetry Ingest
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
@app.route("/", methods=["GET"])
def dashboard_page():
    return send_file(DASHBOARD_FILE)


@app.route("/registry", methods=["GET"])
def registry_page():
    return send_file(REGISTRY_FILE)


@app.route("/brand/<path:filename>", methods=["GET"])
def brand_asset(filename: str):
    return send_from_directory(BRAND_DIR, filename)


# ============================================================ Registry API
@app.route("/api/v1/aerochips", methods=["GET"])
def list_aerochips():
    return jsonify({"aerochips": REGISTRY.list_chips()}), 200


@app.route("/api/v1/aerochips", methods=["POST"])
def create_aerochip():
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
        return jsonify(chip), 201
    except ValueError as e:
        return jsonify({"error": str(e)}), 400


@app.route("/api/v1/aerochips/<aerochip_id>", methods=["PATCH"])
def update_aerochip(aerochip_id: str):
    p = request.get_json(silent=True) or {}
    try:
        return jsonify(REGISTRY.update_chip(aerochip_id, p)), 200
    except ValueError as e:
        return jsonify({"error": str(e)}), 400


@app.route("/api/v1/aerochips/<aerochip_id>/toggle-logging", methods=["POST"])
def toggle_logging(aerochip_id: str):
    chip = REGISTRY.get_chip(aerochip_id)
    if not chip:
        return jsonify({"error": f"Unknown AeroChip '{aerochip_id}'"}), 404
    updated = REGISTRY.update_chip(aerochip_id, {"logging_enabled": not chip["logging_enabled"]})
    print(f"[LOGGING] {aerochip_id} -> {'ON' if updated['logging_enabled'] else 'PAUSED'}", flush=True)
    return jsonify(updated), 200


@app.route("/api/v1/aerochips/<aerochip_id>", methods=["DELETE"])
def delete_aerochip(aerochip_id: str):
    try:
        REGISTRY.delete_chip(aerochip_id)
        with CSV_LOCK:
            CHIP_LAST_SEEN.pop(aerochip_id, None)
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
    return jsonify({"users": REGISTRY.list_users()}), 200


@app.route("/api/v1/users", methods=["POST"])
def create_user():
    p = request.get_json(silent=True) or {}
    try:
        return jsonify(REGISTRY.create_user(p.get("name", ""), p.get("email", ""), p.get("password", ""))), 201
    except ValueError as e:
        return jsonify({"error": str(e)}), 400


# ============================================================ Dashboard & Export
@app.route("/api/v1/dashboard", methods=["GET"])
def dashboard_data():
    chip_filter = request.args.get("aerochip_id", "").strip()
    try:
        limit = max(1, min(500, int(request.args.get("limit", "120"))))
    except ValueError:
        limit = 120

    now_epoch = time.time()
    all_chips = {c["aerochip_id"]: c for c in REGISTRY.list_chips()}

    with CSV_LOCK:
        rows = list(RECENT_ROWS)
        if chip_filter:
            rows = [r for r in rows if r.get("aerochip_id") == chip_filter]
        series = rows[-limit:]
        recent_events = list(reversed(rows[-20:]))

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
            gross_str = r.get("gross_mass_kg", "0.00")
            est_lpg = ""
            if info and tare is not None:
                try:
                    est_lpg = f"{(float(gross_str) - tare):.2f}"
                except ValueError:
                    pass

            stations.append({
                "aerochip_id": cid,
                "chip_name": chip["chip_name"] if chip else cid,
                "cylinder_name": chip["cylinder_name"] if chip else r.get("cylinder_name", "Unassigned Cylinder"),
                "owner_email": chip["owner_email"] if chip else "",
                "logging_enabled": logging_on,
                "gross_mass_kg": gross_str,
                "tare_weight_kg": f"{tare:.2f}" if tare is not None else "",
                "est_lpg_kg": est_lpg,
                "quality": r.get("quality", ""),
                "rssi_dbm": r.get("rssi_dbm", ""),
                "boot_count": r.get("boot_count", ""),
                "queue_depth": r.get("queue_depth", "0"),
                "dropped_count": r.get("dropped_count", "0"),
                "login_ok": r.get("login_ok", "0") == "1",
                "packet_count": info["packet_count"] if info else 0,
                "seconds_since_seen": age if info else None,
                "status": st,
            })

        return jsonify({
            "csv_file": CSV_FILE,
            "db_file": DB_FILE,
            "stats": dict(STATS),
            "stations": stations,
            "series": series,
            "recent_events": recent_events,
        }), 200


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
    if not os.path.exists(CSV_FILE):
        return jsonify({"error": "CSV not created yet"}), 404
    return send_file(CSV_FILE, mimetype="text/csv", as_attachment=True)


init_csv()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    print(f"AeroDose server listening on http://0.0.0.0:{port}", flush=True)
    print(f"  Dashboard : http://127.0.0.1:{port}/", flush=True)
    print(f"  Registry  : http://127.0.0.1:{port}/registry", flush=True)
    print(f"  Database  : {DB_FILE}", flush=True)
    print(f"  ML CSV    : {CSV_FILE}", flush=True)
    app.run(host="0.0.0.0", port=port)
