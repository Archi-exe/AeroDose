"""
AeroDose Telemetry Ingestion Server (Flask)

Keeps backwards compatibility with POST /data (old Wokwi sketch) AND adds:
  - POST /api/v1/measurements        (single reading from AeroChip)
  - POST /api/v1/measurements/batch  (batch replay from 10-byte flash queue)
  - GET  /api/v1/status              (quick health + row count + dedup count)
  - GET  /api/v1/csv                 (download ML-ready CSV in browser)

Features:
  - Thread-safe CSV writes
  - Deduplication/idempotency across retries AND server restarts
  - ML-friendly flat columns (unix_ts, day_of_week, hour_float, quality,
    sample_spread_kg, source=live|replayed, transport=wifi|ble_bridge, rssi_dbm,
    is_simulated, queue_depth, dropped_count)
  - Optional known cylinder tare table (CYLINDER_TARES_KG) — leaves
    est_lpg_mass_kg blank if tare is unknown (never invents fake numbers!)
"""

from collections import deque
from datetime import datetime, timezone
import csv
import os
import threading
import time
from flask import Flask, jsonify, request, send_file, send_from_directory

app = Flask(__name__)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DASHBOARD_FILE = os.path.join(BASE_DIR, "static", "dashboard.html")
BRAND_DIR = os.path.normpath(os.path.join(BASE_DIR, "..", "docs", "brand"))
DEFAULT_CSV = os.path.normpath(
    os.path.join(BASE_DIR, "..", "data", "aerodose_measurements.csv")
)
CSV_FILE = os.path.abspath(os.environ.get("AERODOSE_CSV", DEFAULT_CSV))
CSV_LOCK = threading.Lock()

# Add ONLY verified empty-cylinder tare masses (kg) here.
# Example: {"cyl-014": 15.20}
CYLINDER_TARES_KG: dict[str, float] = {}

CSV_COLUMNS = [
    "received_at_utc",
    "measured_at",
    "unix_ts",
    "time_synced",
    "station_id",
    "cylinder_id",
    "tare_mass_kg",
    "gross_mass_kg",
    "est_lpg_mass_kg",
    "sample_spread_kg",
    "quality",
    "source",
    "transport",
    "rssi_dbm",
    "seq",
    "boot_count",
    "queue_depth",
    "dropped_count",
    "fw_version",
    "is_simulated",
    "day_of_week",
    "hour_float",
]

# In-memory idempotency index + rolling buffer for the live dashboard
SEEN_KEYS: set[tuple[str, str, str, str]] = set()
RECENT_ROWS: deque[dict] = deque(maxlen=500)
STATION_STATE: dict[str, dict] = {}
STATS = {
    "rows_written": 0,
    "duplicates_skipped": 0,
    "invalid_rejected": 0,
    "replayed_count": 0,
}


def record_in_memory(row: dict, seen_epoch: float | None = None) -> None:
    RECENT_ROWS.append(row)
    if row.get("source") == "replayed":
        STATS["replayed_count"] += 1

    sid = row.get("station_id", "")
    if not sid:
        return
    if seen_epoch is None:
        try:
            iso = row.get("received_at_utc", "").replace("Z", "+00:00")
            seen_epoch = datetime.fromisoformat(iso).timestamp()
        except ValueError:
            seen_epoch = time.time()

    prev = STATION_STATE.get(sid)
    count = (prev["packet_count"] + 1) if prev else 1
    STATION_STATE[sid] = {
        "row": row,
        "last_seen_epoch": seen_epoch,
        "packet_count": count,
    }


def make_dedup_key(row: dict) -> tuple[str, str, str, str] | None:
    station = str(row.get("station_id", "")).strip()
    boot = str(row.get("boot_count", "")).strip()
    seq = str(row.get("seq", "")).strip()
    measured_at = str(row.get("measured_at", "")).strip()
    if station and boot != "" and seq != "":
        return (station, boot, seq, "")
    if station and measured_at:
        return (station, "", "", measured_at)
    return None


def init_csv() -> None:
    os.makedirs(os.path.dirname(CSV_FILE), exist_ok=True)
    if not os.path.exists(CSV_FILE) or os.path.getsize(CSV_FILE) == 0:
        with open(CSV_FILE, "w", newline="", encoding="utf-8") as f:
            csv.DictWriter(f, fieldnames=CSV_COLUMNS).writeheader()
        return

    with open(CSV_FILE, "r", newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for existing in reader:
            STATS["rows_written"] += 1
            key = make_dedup_key(existing)
            if key is not None:
                SEEN_KEYS.add(key)
            record_in_memory(existing)


def parse_ml_time_features(unix_ts, time_synced) -> tuple[str, str, str]:
    """Return (unix_ts_str, day_of_week 0=Mon..6=Sun, hour_float 0..24)."""
    if not time_synced or unix_ts in (None, ""):
        return "", "", ""
    try:
        ts_int = int(unix_ts)
        dt = datetime.fromtimestamp(ts_int, tz=timezone.utc)
        hour_float = dt.hour + (dt.minute / 60.0) + (dt.second / 3600.0)
        return str(ts_int), str(dt.weekday()), f"{hour_float:.4f}"
    except (ValueError, TypeError, OSError):
        return "", "", ""


def build_row(payload: dict) -> tuple[dict | None, str | None]:
    received_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    # Gross mass validation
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

    # Time sync & derived ML calendar features (UTC)
    if "time_synced" in payload:
        time_synced = bool(payload.get("time_synced"))
    else:
        time_synced = not measured_at.startswith("UNSYNCED_")

    unix_ts = payload.get("unix_ts")
    if unix_ts in (None, "") and time_synced:
        try:
            iso = measured_at.replace("Z", "+00:00")
            unix_ts = int(datetime.fromisoformat(iso).timestamp())
        except ValueError:
            unix_ts = ""

    unix_ts_str, dow_str, hour_str = parse_ml_time_features(unix_ts, time_synced)

    station_id = str(payload.get("station_id", "legacy-station")).strip()
    cylinder_id = str(payload.get("cylinder_id", "cyl-unassigned")).strip()
    quality = str(payload.get("quality", "LEGACY_UNSPECIFIED")).strip()

    # Honest tare handling: never fabricate tare or remaining LPG!
    tare_str = ""
    est_lpg_str = ""
    if cylinder_id in CYLINDER_TARES_KG:
        tare = CYLINDER_TARES_KG[cylinder_id]
        tare_str = f"{tare:.2f}"
        if quality in ("OK_STABLE", "OK_NOISY", "LEGACY_UNSPECIFIED"):
            est_lpg_str = f"{(gross_mass - tare):.2f}"

    def opt_fmt(val, fmt=None):
        if val is None or val == "":
            return ""
        if fmt is None:
            return str(val)
        return fmt.format(float(val))

    row = {
        "received_at_utc": received_at,
        "measured_at": measured_at,
        "unix_ts": unix_ts_str,
        "time_synced": "1" if time_synced else "0",
        "station_id": station_id,
        "cylinder_id": cylinder_id,
        "tare_mass_kg": tare_str,
        "gross_mass_kg": f"{gross_mass:.2f}",
        "est_lpg_mass_kg": est_lpg_str,
        "sample_spread_kg": opt_fmt(payload.get("sample_spread_kg"), "{:.3f}"),
        "quality": quality,
        "source": str(payload.get("source", "live")),
        "transport": str(payload.get("transport", "wifi")),
        "rssi_dbm": opt_fmt(payload.get("rssi_dbm")),
        "seq": opt_fmt(payload.get("seq")),
        "boot_count": opt_fmt(payload.get("boot_count")),
        "queue_depth": opt_fmt(payload.get("queue_depth")),
        "dropped_count": opt_fmt(payload.get("dropped_count")),
        "fw_version": str(payload.get("fw_version", "legacy")),
        "is_simulated": "1" if bool(payload.get("is_simulated", True)) else "0",
        "day_of_week": dow_str,
        "hour_float": hour_str,
    }
    return row, None


def ingest_records(records: list[dict]) -> dict:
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

            row, err = build_row(rec)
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
            saved += 1
            STATS["rows_written"] += 1

        if rows_to_write:
            with open(CSV_FILE, "a", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
                writer.writerows(rows_to_write)

    return {"saved": saved, "duplicates": duplicates, "errors": errors}


@app.route("/data", methods=["POST"])
def receive_legacy():
    """Backwards-compatible endpoint for the original Wokwi sketch."""
    payload = request.get_json(silent=True) or {}
    res = ingest_records([payload])
    if res["errors"]:
        return jsonify({"status": "error", "details": res["errors"]}), 400
    print(
        f"[LEGACY /data] Time={payload.get('timestamp')} | Mass={payload.get('weight')} "
        f"| saved={res['saved']} dup={res['duplicates']}",
        flush=True,
    )
    return jsonify({"status": "saved", **res}), 200


@app.route("/api/v1/measurements", methods=["POST"])
def receive_single():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"status": "error", "error": "JSON object expected"}), 400
    res = ingest_records([payload])
    if res["errors"]:
        return jsonify({"status": "error", "details": res["errors"]}), 400
    print(
        f"[SINGLE] {payload.get('station_id')} #{payload.get('seq')} | "
        f"{payload.get('measured_at')} | {payload.get('gross_mass_kg')} kg | "
        f"{payload.get('quality')} | {payload.get('source', 'live')} | "
        f"saved={res['saved']} dup={res['duplicates']}",
        flush=True,
    )
    return jsonify({"status": "ok", **res}), 200


@app.route("/api/v1/measurements/batch", methods=["POST"])
def receive_batch():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or not isinstance(payload.get("records"), list):
        return jsonify({"status": "error", "error": "expected {\"records\": [...]}"}), 400
    records = payload["records"]
    res = ingest_records(records)
    print(
        f"[BATCH] {payload.get('station_id', '?')} sent={len(records)} | "
        f"saved={res['saved']} dup={res['duplicates']} err={len(res['errors'])}",
        flush=True,
    )
    # 200 as long as batch format was valid so device can pop accepted rows cleanly
    return jsonify({"status": "ok", **res}), 200


@app.route("/", methods=["GET"])
def dashboard_page():
    return send_file(DASHBOARD_FILE)


@app.route("/brand/<path:filename>", methods=["GET"])
def brand_asset(filename: str):
    return send_from_directory(BRAND_DIR, filename)


@app.route("/api/v1/dashboard", methods=["GET"])
def dashboard_data():
    station_filter = request.args.get("station", "").strip()
    try:
        limit = max(1, min(500, int(request.args.get("limit", "120"))))
    except ValueError:
        limit = 120

    now_epoch = time.time()
    with CSV_LOCK:
        rows = list(RECENT_ROWS)
        if station_filter:
            rows = [r for r in rows if r.get("station_id") == station_filter]
        series = rows[-limit:]
        recent_events = list(reversed(rows[-20:]))

        stations = []
        for sid, info in sorted(STATION_STATE.items()):
            age = max(0, int(now_epoch - info["last_seen_epoch"]))
            if age <= 15:
                st = "ONLINE"
            elif age <= 45:
                st = "STALE"
            else:
                st = "OFFLINE"
            r = info["row"]
            stations.append({
                "station_id": sid,
                "cylinder_id": r.get("cylinder_id", "cyl-unassigned"),
                "gross_mass_kg": r.get("gross_mass_kg", "0.00"),
                "tare_mass_kg": r.get("tare_mass_kg", ""),
                "est_lpg_mass_kg": r.get("est_lpg_mass_kg", ""),
                "quality": r.get("quality", ""),
                "rssi_dbm": r.get("rssi_dbm", ""),
                "boot_count": r.get("boot_count", ""),
                "queue_depth": r.get("queue_depth", "0"),
                "dropped_count": r.get("dropped_count", "0"),
                "is_simulated": r.get("is_simulated", "1") == "1",
                "packet_count": info["packet_count"],
                "seconds_since_seen": age,
                "status": st,
            })

        return jsonify({
            "csv_file": CSV_FILE,
            "stats": dict(STATS),
            "stations": stations,
            "series": series,
            "recent_events": recent_events,
        }), 200


@app.route("/api/v1/status", methods=["GET"])
def status():
    return jsonify({
        "service": "aerodose-flask-ingest",
        "csv_file": os.path.abspath(CSV_FILE),
        "known_tares": CYLINDER_TARES_KG,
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
    print(f"Logging ML-ready CSV to: {os.path.abspath(CSV_FILE)}", flush=True)
    app.run(host="0.0.0.0", port=port)
