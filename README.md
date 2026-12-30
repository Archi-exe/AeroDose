<p align="center">
  <img src="docs/brand/aerodose-lockup.jpg" alt="AeroDose" width="420" />
</p>

<p align="center">
  <strong>Non-invasive LPG inventory monitoring &amp; adaptive consumption forecasting prototype</strong><br />
  ESP32 <strong>AeroChip</strong> &middot; 10-Byte Flash Ring Buffer &middot; Modular Flask API &middot; Owner, Customer &amp; Mobile PWA Portals
</p>

<p align="center">
  <a href="https://github.com/Archi-exe/AeroDose/actions/workflows/ci.yml"><img src="https://github.com/Archi-exe/AeroDose/actions/workflows/ci.yml/badge.svg" alt="CI" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-All%20Rights%20Reserved-red.svg" alt="License: Proprietary — All Rights Reserved" /></a>
  <img src="https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white" alt="Python 3.11+" />
  <img src="https://img.shields.io/badge/platform-ESP32%20%7C%20Wokwi-orange" alt="ESP32 | Wokwi" />
</p>

<p align="center">
  <a href="https://archi-exe.github.io/AeroDose/"><strong>Live Project Page &rarr;</strong></a>
  &nbsp;&bull;&nbsp;
  <a href="docs/HLD.md">HLD</a>
  &nbsp;&bull;&nbsp;
  <a href="docs/LLD.md">LLD</a>
  &nbsp;&bull;&nbsp;
  <a href="docs/MATTER.md">Matter</a>
  &nbsp;&bull;&nbsp;
  <a href="docs/AeroDose_Project_Dossier.txt">Project Dossier</a>
  &nbsp;&bull;&nbsp;
  <a href="CONTRIBUTING.md">Contributing</a>
  &nbsp;&bull;&nbsp;
  <a href="CHANGELOG.md">Changelog</a>
</p>

---

## 1. Prototype Scope & Honesty Note

AeroDose is an **active engineering prototype** built for simulation, bench testing, and commercial kitchen evaluation. All simulator and Wokwi readings are explicitly tagged `is_simulated: true`. Remaining LPG mass and depletion forecasts are **only** computed when an explicit cylinder tare weight (`tare_weight_kg`) is configured. AeroDose does **not** currently claim gas-leak detection, valve shutoff control, or safety certification.

---

## 2. Current Implementation Status

| Component | Status | Location |
|---|---|---|
| **ESP32 AeroChip firmware** (HX711 median burst, NTP/IST, Wi-Fi backoff, two-way pause/rename, 10-byte LittleFS ring buffer + CRC-8) | **Implemented** | `firmware/aerochip/` |
| **BLE phone-bridge fallback** | **Interface stub** | `firmware/aerochip/src/transport_ble.cpp` (Wokwi does not simulate BLE) |
| **Modular Flask API & persistence** (SQLite WAL + ML-ready CSV, idempotent dedup, gzip + ETag caching, structured logging) | **Implemented** | `server/` |
| **Adaptive probabilistic depletion engine** (refill segmentation, split-half regime homogeneity, P10/P50/P90 ETA) | **Implemented** | `server/prediction.py` |
| **Owner Console** (fleet overview, bidirectional user↔chip links, telemetry health, font themes, CSV export) | **Implemented** | `server/static/dashboard.html`, `registry.html` |
| **Customer Portal** (initials/email + QR login, forgot-password flow, soft-remove with 7-day undo, orange activity calendar) | **Implemented** | `server/static/portal.html` |
| **Installable Mobile App (PWA)** (5 tabs, live camera QR scanner, offline shell, auto-redirect for Android) | **Implemented** | `server/static/app.html`, `manifest.json`, `sw.js` |
| **Virtual Restaurant Simulator** (CLI + interactive browser kitchen simulator) | **Implemented** | `simulator/virtual_restaurant.py`, `server/static/kitchen.html` |
| **Automated Test Suite & GitHub Actions CI** (unit tests, API integration tests, JS syntax checks, secret leak guard) | **Implemented** | `tests/`, `.github/workflows/ci.yml` |
| **ML-assisted demand forecasting** (Ridge, Gradient Boosting, Random Forest; causal 15-min bins, 80/20 holdout vs baseline) | **Implemented (Beta)** | `server/ml_forecast.py`, `server/requirements-ml.txt` |

Fallback chain on every AeroChip reading:

`Wi-Fi (single POST)` &rarr; *(if failed)* &rarr; `BLE Phone Bridge (stub in Wokwi)` &rarr; *(if unavailable)* &rarr; `10-Byte LittleFS Ring Buffer` &rarr; *(when Wi-Fi returns)* &rarr; `Idempotent Batch Replay POST`

---

## 3. Repository Structure

```text
AeroDose/
├── .github/
│   ├── ISSUE_TEMPLATE/             # Structured Bug Report & Feature Request forms
│   ├── workflows/ci.yml            # CI: Python compile, unittest, JS syntax, secret guard
│   └── pull_request_template.md    # Standard PR verification checklist
├── .env.example                    # Documented server environment variables
├── CHANGELOG.md                    # Mandatory newest-first change log & rationale
├── CODE_OF_CONDUCT.md              # Community guidelines (Contributor Covenant v2.1)
├── CONTRIBUTING.md                 # Setup, coding conventions & PR checklist
├── GEMINI.md                       # Project-wide engineering & honesty rules
├── LICENSE                         # Proprietary — All Rights Reserved
├── SECURITY.md                     # Private vulnerability disclosure & prod checklist
├── README.md                       # Project overview (this file)
├── docs/
│   ├── index.html                  # GitHub Pages showcase site
│   ├── AeroDose_Project_Dossier.txt# Master technical dossier & roadmap
│   └── brand/                      # Logos, PWA icons & optimized WebP banners
├── firmware/
│   └── aerochip/                   # PlatformIO + Wokwi ESP32 project
│       ├── platformio.ini          # ESP32 DevKit V1, LittleFS, HX711 config
│       ├── wokwi.toml              # Wokwi for VS Code simulator entrypoint
│       ├── diagram.json            # HX711 (GPIO4/18), LED (GPIO2), Outage btn (GPIO25)
│       ├── partitions.csv          # 4 MB layout (1.375 MB LittleFS ring partition)
│       ├── include/                # Modular headers + secrets.example.h
│       └── src/                    # main.cpp + hardware, storage, time & Wi-Fi modules
├── server/
│   ├── config.py                   # Env config, paths, CSV schema & rotating logging
│   ├── registry.py                 # SQLite WAL persistence (users, chips, measurements)
│   ├── prediction.py               # Pure adaptive-timeframe OLS probabilistic engine
│   ├── auth.py                     # HMAC-SHA256 cookies, RBAC & Android detection
│   ├── telemetry.py                # Thread-safe ingest, dedup, CSV log & TTL cache
│   ├── dashboard_service.py        # Owner console aggregation & operational insights
│   ├── server.py                   # Flask app factory (create_app) & HTTP routes
│   ├── requirements.txt            # Python dependencies (flask>=3.0.0)
│   ├── test_client.py              # Zero-dependency live smoke test script
│   └── static/                     # Owner, Customer, Registry, Kitchen & PWA UIs
├── simulator/
│   └── virtual_restaurant.py       # 3-station meal-curve telemetry simulator
├── tests/
│   ├── test_prediction.py          # Probabilistic forecast unit tests
│   ├── test_registry.py            # SQLite registry & validation unit tests
│   └── test_api.py                 # Flask API integration & security tests
├── data/                           # Local runtime SQLite DB & CSV (gitignored)
└── archive/                        # Original v0 server & browser Wokwi export (reference)
```

---

## 4. Quick Start

### A. Backend Server
```bash
# bash / zsh
python3 -m venv .venv && source .venv/bin/activate
pip install -r server/requirements.txt
python3 server/server.py
```
```fish
# fish (using an existing venv such as molten)
/home/archy/.venvs/molten/bin/python server/server.py
```

Open:
- **Login / Portal:** `http://127.0.0.1:5000/` (Owner login routes to the Owner Console; Customer routes to the Kitchen Portal; Android browsers auto-redirect to `/app`)
- **Mobile App PWA:** `http://127.0.0.1:5000/app` (`?desktop=1` forces desktop view)
- **Virtual Kitchen UI:** `http://127.0.0.1:5000/kitchen`
- **Status JSON:** `http://127.0.0.1:5000/api/v1/status`

See [`.env.example`](.env.example) for `AERODOSE_SESSION_SECRET`, `AERODOSE_COOKIE_SECURE`, `AERODOSE_ALLOW_DEMO_RESET`, and `AERODOSE_LOG_FILE`.

### B. Virtual Restaurant Simulator (CLI)
```fish
python3 simulator/virtual_restaurant.py --backfill-hours 2 --interval 5
```

### C. ESP32 Firmware (PlatformIO + Wokwi for VS Code)
1. Copy `firmware/aerochip/include/secrets.example.h` &rarr; `firmware/aerochip/include/secrets.h`.
2. Open `firmware/aerochip/` in VS Code with **PlatformIO IDE** and **Wokwi Simulator**.
3. Verify `SERVER_BASE_URL` in `include/config.h` (`http://host.wokwi.internal:5000` for local Wokwi Private Gateway, or your `https://` tunnel URL for public/hardware testing).
4. Build with PlatformIO (`✓`), then press `F1` &rarr; **`Wokwi: Start Simulator`**.

**Serial Monitor commands (`115200` baud):** `s` status &bull; `i` identity/QR &bull; `o` toggle outage &bull; `b` pack &amp; buffer test record &bull; `d` dump ring buffer &bull; `f` flush now &bull; `t` tare &bull; `r` soft restart &bull; `c` clear queue &bull; `h` help.

> **Hardware safety reminder:** `AUTO_TARE_ON_BOOT` is `1` for Wokwi convenience — set it to `0` on physical ESP32 hardware so rebooting with a cylinder seated on the scale does not zero out its mass.

---

## 5. Verification & Tests

```bash
# Run full automated unit & API test suite (zero extra packages needed)
python3 -m unittest discover -s tests -v

# Check Python & JavaScript syntax
python3 -m py_compile server/*.py simulator/*.py tests/*.py
node --check server/static/aerodose-theme.js
node --check server/static/aerodose-calendar.js
node --check server/static/sw.js

# Optional smoke test against a running local server
python3 server/test_client.py
```

---

## 6. Why 10-Byte Bit-Packing?

| Format | Approx. Size / Reading | Readings in 600 KB | Offline @ 5 s | Offline @ 30 s |
|---|---|---|---|---|
| Rich JSON | `~310 B` | ~1,980 | ~2.7 hrs | ~16.5 hrs |
| Minimal CSV | `32 B` | ~19,200 | ~1.1 days | ~6.7 days |
| **`PackedRecord`** | **`10 B`** | **`60,000`** | **`3.47 days`** | **`20.8 days`** |

Encoded with explicit portable bit shifts/masks and **CRC-8/SMBUS** (`poly 0x07`) in `firmware/aerochip/src/storage_pack.cpp`:
- **Bytes 0–3 (`uint32`):** `[29:0]` seconds since `2026-01-01T00:00:00Z` (~34 yrs) or uptime | `[30]` `time_synced` | `[31]` `is_simulated`
- **Bytes 4–6 (24 bits):** `[13:0]` gross mass (`-5.00` to `+158.83 kg`, `0.01 kg` step) | `[16:14]` `quality` | `[23:17]` `rssi_enc`
- **Bytes 7–8 (`uint16`):** low 16 bits of monotonic `seq` (safe reconstruction because `60,000 < 65,536`)
- **Byte 9 (`uint8`):** `CRC-8/SMBUS` over bytes `0..8`

---

## 7. Security & Production Notes

Read [`SECURITY.md`](SECURITY.md) before exposing the server beyond localhost. Key requirements: set a persistent `AERODOSE_SESSION_SECRET`, set `AERODOSE_COOKIE_SECURE=1` behind HTTPS, set `AERODOSE_ALLOW_DEMO_RESET=0` once SMTP is attached, enable TLS Root CA pinning on the ESP32, and run behind a production WSGI server (`gunicorn`) rather than Flask's dev server.

---

## 8. License

Proprietary software — **All Rights Reserved**. See [`LICENSE`](LICENSE). No copying, modification, redistribution, or use is permitted without prior written permission.
