"""
Quick local test client (Python stdlib only — no extra packages needed).
Tests live single upload, duplicate idempotency, batch replay, and legacy /data
against http://127.0.0.1:5000 (or pass a custom base URL as argv[1]).
"""

import json
import sys
import time
import urllib.request

BASE = sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://127.0.0.1:5000"


def post(path: str, body: dict) -> None:
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        f"{BASE}{path}",
        data=data,
        headers={
            "Content-Type": "application/json",
            "ngrok-skip-browser-warning": "true",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        print(path, resp.status, resp.read().decode("utf-8"))


now = int(time.time())
iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))

single = {
    "schema_version": 1,
    "station_id": "aerochip-001",
    "cylinder_id": "cyl-unassigned",
    "fw_version": "0.2.0-net",
    "is_simulated": True,
    "seq": 1,
    "boot_count": 1,
    "measured_at": iso,
    "time_synced": True,
    "unix_ts": now,
    "gross_mass_kg": 24.82,
    "sample_spread_kg": 0.02,
    "quality": "OK_STABLE",
    "source": "live",
    "transport": "wifi",
    "rssi_dbm": -64,
    "queue_depth": 0,
    "dropped_count": 0,
}

print("1) Live single POST:")
post("/api/v1/measurements", single)

print("2) Duplicate retry (should report duplicates=1, saved=0):")
post("/api/v1/measurements", single)

print("3) Offline batch replay (2 new records + 1 duplicate):")
batch = {
    "station_id": "aerochip-001",
    "records": [
        {**single, "seq": 1, "source": "replayed", "rssi_dbm": None},
        {**single, "seq": 2, "gross_mass_kg": 24.75, "source": "replayed", "rssi_dbm": None, "sample_spread_kg": None},
        {**single, "seq": 3, "gross_mass_kg": 24.69, "source": "replayed", "rssi_dbm": None, "sample_spread_kg": None},
    ],
}
post("/api/v1/measurements/batch", batch)

print("4) Legacy /data endpoint:")
post("/data", {"timestamp": "UNSYNCED_12s", "weight": 24.50})

with urllib.request.urlopen(f"{BASE}/api/v1/status", timeout=10) as resp:
    print("5) Server status:", resp.read().decode("utf-8"))
