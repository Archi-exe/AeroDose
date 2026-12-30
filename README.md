<p align="center">
  <img src="docs/brand/aerodose-lockup.jpg" alt="AeroDose" width="420" />
</p>

<p align="center">
  <strong>Non-invasive LPG inventory monitoring &amp; telemetry prototype</strong><br />
  ESP32 <strong>AeroChip</strong> &bull; 10-Byte Bit-Packed Flash Ring Buffer &bull; Live Dashboard &amp; ML-Ready CSV
</p>

<p align="center">
  <a href="https://archi-exe.github.io/AeroDose/"><strong>Live Project Page &rarr;</strong></a>
  &nbsp;&bull;&nbsp;
  <a href="docs/AeroDose_Project_Dossier.txt">Project Dossier</a>
  &nbsp;&bull;&nbsp;
  <a href="CHANGELOG.md">Changelog</a>
</p>

---

## 1. Current Implementation Status

| Component | Status | Location |
|---|---|---|
| **1. Wi-Fi upload** (HTTPS/HTTP JSON, single + batch replay, exponential backoff) | **Implemented** | `firmware/aerochip/src/transport_wifi.cpp` |
| **2. BLE fallback** (AeroChip → phone → server) | **Clean stub / interface** | `firmware/aerochip/src/transport_ble.cpp` (Wokwi does **not** simulate BLE) |
| **3. Local ROM/flash storage** (10-byte bit-packed ring buffer + CRC-8 + atomic header) | **Implemented** | `firmware/aerochip/src/storage_pack.cpp`, `storage_queue.cpp` |
| **ML-ready CSV server** (dedup/idempotency, UTC + calendar features, live vs replayed, legacy `/data`) | **Implemented** | `server/server.py` |

Fallback chain on every reading:
`Wi-Fi (single POST)` → *(if down/failed)* → `BLE Phone Bridge (stub in Wokwi)` → *(if disabled/unavailable)* → `10-byte Bit-Packed LittleFS Ring Buffer` → *(when Wi-Fi returns)* → `Batch Replay POST`

---

## 2. Project Layout

```text
AeroDose/
├── README.md                         # This guide
├── CHANGELOG.md                      # Running log of every change & rationale
├── .gitignore                        # Keeps venvs/pycache out of Git
├── docs/
│   └── AeroDose_Project_Dossier.txt  # Master project dossier & roadmap
├── firmware/
│   └── aerochip/                     # PlatformIO + Wokwi project (also flashes real ESP32)
│       ├── platformio.ini            # ESP32 board, LittleFS, HX711 lib_deps
│       ├── wokwi.toml                # Points Wokwi for VS Code at .pio/build/esp32dev/
│       ├── diagram.json              # Fixed circuit (HX711 + LED on D2 + Outage btn on D25)
│       ├── partitions.csv            # 4 MB ESP32 table (1.375 MB spiffs/LittleFS partition)
│       ├── include/                  # config.h, types.h, sensor_hx711.h, time_sync.h, storage_*, transport_*
│       └── src/                      # main.cpp + modular .cpp implementations
├── server/
│   ├── server.py                     # Flask server (/data, /api/v1/measurements, /batch, /status, /csv)
│   ├── requirements.txt              # flask>=3.0.0
│   └── test_client.py                # Zero-dependency stdlib smoke test
├── data/
│   ├── aerodose_measurements.csv     # Created automatically when server.py starts
│   └── legacy/
│       └── weights_log.csv           # Original header-only CSV from v0
└── archive/
    ├── server_legacy.py              # Original 28-line Flask server (reference)
    └── wokwi_original/               # Original Wokwi export from Aerodose67 (reference)
```

---

## 3. Why Bit-Packing? (10 Bytes vs CSV vs JSON)

| Format | Example / Size per reading | Readings in 600 KB | Offline time @ 5 s | Offline time @ 30 s |
|---|---|---|---|---|
| **Rich JSON** | `~310 B` | ~1,980 | ~2.7 hrs | ~16.5 hrs |
| **Minimal CSV** | `32 B` (`2026-12-30T10:15:30+05:30,24.82\n`) | ~19,200 | ~1.1 days | ~6.7 days |
| **PackedRecord** | **`10 B`** | **`60,000`** | **`3.47 days`** | **`20.8 days`** |

Bit layout (`firmware/aerochip-wokwi/storage_pack.cpp` — explicit shifts/masks, **never** C++ bitfields):
- **Bytes 0–3 (`uint32`):** `[29:0]` seconds since `2026-01-01T00:00:00Z` (~34 yrs) or uptime | `[30]` `time_synced` | `[31]` `is_simulated`
- **Bytes 4–6 (24 bits):** `[13:0]` gross mass fixed-point (`-5.00` to `+158.83 kg`, `0.01 kg` step) | `[16:14]` `quality` (3 bits) | `[23:17]` `rssi_enc` (`0` = offline, `1..127` = `-dBm`)
- **Bytes 7–8 (`uint16`):** low 16 bits of monotonic `seq` (safe reconstruction because `RING_MAX_RECORDS = 60000 < 65536`)
- **Byte 9 (`uint8`):** `CRC-8/SMBUS` (`poly 0x07`) over bytes `0..8`

**Next learning upgrade later:** **Delta + varint (or Gorilla) compression** — since LPG mass changes slowly between samples, delta-encoding `(dt, dm)` shrinks records further to ~2–4 bytes/reading.

---

## 4. How to Run Right Now

### A. Start the Flask Server + ngrok
```bash
cd /home/archy/Code-Projs/AeroDose/server
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python3 server.py
```
`server.py` writes directly to `AeroDose/data/aerodose_measurements.csv` regardless of which directory you launch it from (override via `AERODOSE_CSV` env var if desired).

In another terminal:
```bash
ngrok http 5000
```
Copy the **`https://...`** ngrok URL into `SERVER_BASE_URL` inside `firmware/aerochip-wokwi/config.h`.

Quick smoke test (in a third terminal, no extra packages needed):
```bash
python3 /home/archy/Code-Projs/AeroDose/server/test_client.py
```
Inspect `http://127.0.0.1:5000/api/v1/status` or download `http://127.0.0.1:5000/api/v1/csv`.

### B. Build & Simulate in VS Code (PlatformIO + Wokwi)
1. Open the firmware folder directly in VS Code:
   ```fish
   code /home/archy/Code-Projs/AeroDose/firmware/aerochip
   ```
2. Verify `SERVER_BASE_URL` in `include/config.h` matches your live `https://...` ngrok URL.
3. Click the **PlatformIO Build (`✓`)** icon in the bottom status bar (first build downloads the ESP32 toolchain + `HX711` library).
4. Press `F1` → **`Wokwi: Start Simulator`** (opens the interactive diagram + Serial Monitor right inside VS Code!).

### C. Interactive Tests (Serial Monitor)
- `s` — status + compression stats
- `o` (or click red **Outage** button on GPIO25) — toggle simulated Wi-Fi outage (forces 10-byte flash buffering)
- `b` — pack & push a fake `24.82 kg` test record + print raw 10-byte hex dump
- `d` — dump up to 10 records from `/ring.bin`
- `o` again (or `f`) — restore Wi-Fi and watch **batch replay** land in `data/aerodose_measurements.csv` with `source=replayed` and zero duplicates
- `r` — soft restart ESP32 (watch `boot_count` increment in NVS)
- `t` — manual tare
- `c` — clear queue
- `h` — help menu

> **Wokwi flash caveat:** Within a single simulation session, `/ring.bin` and NVS survive soft resets (`ESP.restart()`). Stopping or reloading the browser tab wipes emulated flash back to empty. Real power-cut retention requires physical ESP32 hardware.

> **Boot tare reminder:** `AUTO_TARE_ON_BOOT` is `1` for Wokwi convenience — set it to `0` on real hardware so a reboot with a cylinder seated on the scale doesn't zero out its weight.

---

## 5. Tooling & Architecture Notes

1. **Tooling path:** Wokwi browser + Flask/ngrok (now) → **VS Code + PlatformIO + Wokwi for VS Code** (next upgrade for real folders/Git/flashing) → **Physical ESP32 DevKit V1** (required for BLE, Matter, real power cuts, HX711 calibration) → **Python virtual station simulator** (for scaling & ML data).
2. **BLE fallback (real hardware):** Use `NimBLE-Arduino` sending the exact same 10-byte `PackedRecord` over a custom GATT Notify characteristic (fits inside a 20-byte BLE payload without MTU splitting) to a phone app that relays to `/api/v1/measurements/batch` with `transport: "ble_bridge"`.
3. **Matter integration:** Classic ESP32 DevKit V1 supports Matter over **Wi-Fi** (not Thread — Thread needs ESP32-C6/H2) via **ESP-IDF + `esp-matter`**. BLE is used for QR commissioning rather than continuous cloud fallback, and Apple/Google Home lack a native "LPG cylinder kg" device type — so keep AeroChip → HTTPS/MQTT → AeroDose backend as the primary telemetry path, and add a Matter Bridge / Home Assistant bridge (or vendor cluster) later.
