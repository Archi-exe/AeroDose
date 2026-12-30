"""Matter 1.4/1.5 Bridged Device & Custom Vendor Cluster mapper for AeroDose.

Maps AeroChip telemetry and forecast payloads into an honest, Matter-compliant
endpoint tree under a single Bridge `AggregatorEndpoint`:

  - Endpoint 0 : Root Node (Bridge BasicInformation, VID 0xFFF1 test vendor ID)
  - Endpoint 1 : Aggregator Endpoint (container for bridged AeroChips)
  - Endpoint N : Bridged AeroChip child device
      * BridgedDeviceBasicInformation (0x0039) -> nodeLabel, serialNumber, reachable
      * OnOff                         (0x0006) -> maps STRICTLY to `logging_enabled`
                                                  (pause/resume telemetry — NOT a gas valve!)
      * AeroDose LpgMass Cluster   (0xFFF1FC01) -> vendor-specific cluster (0xFC00..0xFFFF)
                                                   carrying gross/tare/LPG grams, burn rate,
                                                   P50 ETA minutes, quality & is_simulated.

Note: `0xFFF1` is the official CSA test Vendor ID for development prototypes.
This module does NOT claim CSA certification, leak detection, or valve shutoff.
"""

import hashlib
import os

from dashboard_service import build_dashboard_payload
from telemetry import TelemetryStore

# CSA test Vendor ID & AeroDose vendor-specific cluster ID (range 0xFC00..0xFFFF)
MATTER_TEST_VENDOR_ID = 0xFFF1
MATTER_BRIDGE_PRODUCT_ID = 0x8001
MATTER_CHIP_PRODUCT_ID = 0x8002
MATTER_LPG_CLUSTER_ID = "0xFFF1FC01"

# Standard Matter cluster IDs referenced in mapped payload
CLUSTER_BRIDGED_BASIC_INFO = "0x0039"
CLUSTER_ON_OFF = "0x0006"

# Nominal LPG fill weights inferred ONLY when explicitly matched by label (optional %)
# If unknown, est_lpg_pct remains None so we never fabricate cylinder capacity.
_KNOWN_NOMINAL_FILL_G = {
    "14.2": 14200,
    "19": 19000,
    "5": 5000,
}


def get_matter_token() -> str:
    """Return optional shared token for headless Matter Bridge polling."""
    return os.environ.get("AERODOSE_MATTER_TOKEN", "").strip()


def derive_endpoint_number(aerochip_id: str, used: set[int]) -> int:
    """Deterministically map an `aerochip_id` to a Matter endpoint number (>= 2).

    Endpoint 0 is Root Node and Endpoint 1 is the Aggregator. Collisions are
    resolved by linear probing so controllers see stable endpoint IDs across restarts.
    """
    digest = hashlib.blake2b(aerochip_id.encode("utf-8"), digest_size=2).digest()
    ep = 2 + (int.from_bytes(digest, "big") % 60000)
    while ep in used:
        ep = 2 if ep >= 65000 else ep + 1
    used.add(ep)
    return ep


def _to_grams(val_kg) -> int | None:
    """Convert kg value (str/float/None) to integer grams, returning None if absent."""
    if val_kg in (None, ""):
        return None
    try:
        return max(0, int(round(float(val_kg) * 1000.0)))
    except (TypeError, ValueError):
        return None


def _infer_nominal_fill_grams(cylinder_name: str) -> int | None:
    """Infer nominal LPG fill ONLY when the label explicitly starts with 5/14.2/19 kg."""
    low = (cylinder_name or "").strip().lower()
    for prefix, grams in _KNOWN_NOMINAL_FILL_G.items():
        if low.startswith(f"{prefix}kg") or low.startswith(f"{prefix} kg"):
            return grams
    return None


def station_to_matter_endpoint(station: dict, endpoint_id: int) -> dict:
    """Translate a single AeroDose dashboard station dict into a Matter endpoint spec."""
    gross_g = _to_grams(station.get("gross_mass_kg")) if station.get("seconds_since_seen") is not None else None
    tare_g = _to_grams(station.get("tare_weight_kg"))
    est_lpg_g = _to_grams(station.get("est_lpg_kg")) if tare_g is not None else None

    nominal_g = _infer_nominal_fill_grams(station.get("cylinder_name", ""))
    est_lpg_pct = None
    if est_lpg_g is not None and nominal_g and nominal_g > 0:
        est_lpg_pct = max(0, min(100, int(round((est_lpg_g / nominal_g) * 100))))

    prob = station.get("probabilistic") or {}
    burn_g_hr = _to_grams(prob.get("rate_p50"))
    eta_p50_hrs = prob.get("eta_p50_hrs")
    eta_p50_min = int(round(float(eta_p50_hrs) * 60.0)) if eta_p50_hrs is not None else None

    reachable = station.get("status") in ("ONLINE", "STALE", "PAUSED")
    is_sim = True  # Prototype safety default until real hardware telemetry flag is persisted per chip

    return {
        "endpoint_id": endpoint_id,
        "aerochip_id": station["aerochip_id"],
        "device_type": "BridgedNode + OnOff (Logging Control) + Vendor LPG Mass",
        "clusters": {
            CLUSTER_BRIDGED_BASIC_INFO: {
                "cluster_name": "BridgedDeviceBasicInformation",
                "nodeLabel": station.get("chip_name") or station["aerochip_id"],
                "productName": "AeroChip LPG Monitor (Prototype)",
                "productLabel": station.get("cylinder_name") or "Unassigned Cylinder",
                "serialNumber": station["aerochip_id"],
                "reachable": reachable,
                "softwareVersionString": "0.4.0-simple",
            },
            CLUSTER_ON_OFF: {
                "cluster_name": "OnOff",
                "semantic_note": "Maps strictly to telemetry logging_enabled (NOT a gas valve).",
                "onOff": bool(station.get("logging_enabled", True)),
            },
            MATTER_LPG_CLUSTER_ID: {
                "cluster_name": "AeroDoseLpgMass (Vendor-Specific)",
                "grossMassGrams": gross_g,
                "tareWeightGrams": tare_g,
                "estLpgGrams": est_lpg_g,
                "estLpgPercent": est_lpg_pct,
                "burnRateGramsPerHour": burn_g_hr,
                "etaP50Minutes": eta_p50_min,
                "etaText": station.get("eta_text") or "—",
                "qualityCode": station.get("quality") or "UNKNOWN",
                "cylinderName": station.get("cylinder_name") or "Unassigned Cylinder",
                "status": station.get("status") or "OFFLINE",
                "isSimulated": is_sim,
            },
        },
    }


def build_matter_state(store: TelemetryStore, csv_file: str, db_file: str) -> dict:
    """Build the full Matter Bridge state snapshot for `/api/v1/matter/state`."""
    dash = build_dashboard_payload(store, "", 1, csv_file, db_file)
    stations = dash.get("stations") or []

    used_eps: set[int] = set()
    endpoints = [
        station_to_matter_endpoint(st, derive_endpoint_number(st["aerochip_id"], used_eps))
        for st in sorted(stations, key=lambda s: s["aerochip_id"])
    ]

    return {
        "schema": "aerodose-matter-bridge/v1",
        "certified": False,
        "prototype_note": (
            "Uses CSA test Vendor ID 0xFFF1 and vendor-specific cluster 0xFFF1FC01. "
            "OnOff toggles telemetry logging only — no gas valve control or leak detection."
        ),
        "bridge": {
            "vendor_id": f"0x{MATTER_TEST_VENDOR_ID:04X}",
            "product_id": f"0x{MATTER_BRIDGE_PRODUCT_ID:04X}",
            "chip_product_id": f"0x{MATTER_CHIP_PRODUCT_ID:04X}",
            "vendor_cluster_id": MATTER_LPG_CLUSTER_ID,
            "product_name": "AeroDose Matter Bridge",
            "node_label": "AeroDose LPG Bridge",
            "discriminator": int(os.environ.get("AERODOSE_MATTER_DISCRIMINATOR", "3840")),
            "passcode": int(os.environ.get("AERODOSE_MATTER_PASSCODE", "20202021")),
            "port": int(os.environ.get("AERODOSE_MATTER_PORT", "5540")),
        },
        "endpoint_count": len(endpoints),
        "endpoints": endpoints,
    }
