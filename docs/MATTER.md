# AeroDose Matter Integration Guide

> **Prototype honesty note:** AeroDose uses the official **CSA test Vendor ID `0xFFF1`** and a **vendor-specific cluster `0xFFF1FC01`**. It is **not** CSA-certified. Standard `OnOff` (`0x0006`) controls **telemetry logging (`logging_enabled`) only** — never a gas valve.

---

## 1. Two Ways to Run Matter with AeroDose

| Path | Works Today? | Hardware Needed | Best For |
|---|---|---|---|
| **A. AeroDose Matter Bridge (`matter/bridge.mjs`)** | **Yes** | Laptop running Node.js v20+ | Commissioning simulated **Wokwi + Virtual Kitchen** AeroChips into Apple Home, Google Home, or Home Assistant over LAN |
| **B. Native ESP32 Matter-over-Wi-Fi (`esp-matter`)** | **Interface scaffold** (`ENABLE_MATTER=0`) | Physical **ESP32 DevKit V1** (Wi-Fi) or **ESP32-C6/H2** (Thread) | Future direct-to-fabric field devices using ESP-IDF + `esp-matter` |

> Wokwi cannot simulate BLE commissioning or full Matter fabrics, which is why Path A (backend Bridge) is the recommended way to demonstrate Matter right now.

---

## 2. Cluster Mapping (Matches `server/matter_bridge.py`)

| Endpoint | Cluster | ID | Attribute Mapping |
|---|---|---|---|
| `0` | `BasicInformation` | `0x0028` | Bridge identity (`VID 0xFFF1`, `PID 0x8001`) |
| `1` | `Aggregator` | — | Container grouping all bridged AeroChips |
| `2+` | `BridgedDeviceBasicInformation` | `0x0039` | `nodeLabel` (chip name), `productLabel` (cylinder label), `serialNumber` (`aerochip_id`), `reachable` |
| `2+` | `OnOff` | `0x0006` | `onOff` ↔ `logging_enabled` (**two-way pause/resume**, NOT a gas valve) |
| `2+` | `AeroDoseLpgMass` (Vendor) | `0xFFF1FC01` | `grossMassGrams`, `tareWeightGrams` (`null` when unknown), `estLpgGrams`, `estLpgPercent`, `burnRateGramsPerHour`, `etaP50Minutes`, `qualityCode`, `isSimulated` |

> Consumer apps (Apple Home / Google Home) do not natively render custom LPG mass clusters, so they see the `OnOff` logging toggle and reachable status while Home Assistant / custom Matter controllers can read the full `0xFFF1FC01` payload via `GET /api/v1/matter/state`.

---

## 3. Run the Matter Bridge (`fish`)

### Step 1 — Set a bridge token & start the AeroDose server
```fish
set -x AERODOSE_MATTER_TOKEN dev-matter-token
/home/archy/.venvs/molten/bin/python /home/archy/Code-Projs/AeroDose/server/server.py
```

### Step 2 — Dry-run (zero extra packages needed!)
```fish
cd /home/archy/Code-Projs/AeroDose/matter
set -x AERODOSE_MATTER_TOKEN dev-matter-token
node bridge.mjs --dry-run
```

### Step 3 — Start the live Matter Bridge (commission via QR / manual code)
```fish
cd /home/archy/Code-Projs/AeroDose/matter
npm install
set -x AERODOSE_MATTER_TOKEN dev-matter-token
npm start
```

Scan the printed Matter QR code (or enter manual pairing code / default test passcode `20202021`, discriminator `3840`) in Home Assistant, Apple Home, or Google Home on the same LAN.

---

## 4. Native ESP32 Roadmap (Physical Hardware Only)
- **Classic ESP32 DevKit V1:** Supports Matter over **Wi-Fi** (not Thread) via **ESP-IDF + `esp-matter`**. BLE is used during initial QR commissioning only.
- **ESP32-C6 / ESP32-H2:** Required if you want low-power **Matter over Thread** for battery-powered cylinder scales.
- **Keep AeroDose backend primary:** Continue sending high-resolution 10-byte flash-buffered telemetry over HTTPS/MQTT for forecasting and history; treat Matter as an ecosystem control/status bridge.
