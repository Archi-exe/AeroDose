# AeroDose — High-Level Design (HLD)

> **Status:** Active engineering prototype (`2026-12-30`). All simulated and Wokwi streams are tagged `is_simulated: true`. This design explicitly excludes unbuilt features (gas-leak detection, valve shutoff, safety certification, and live ML inference).

---

## 1. System Purpose & Goals

AeroDose monitors commercial kitchen LPG cylinder inventory non-invasively by weighing cylinders on an **ESP32 AeroChip** platform, buffering readings reliably across network outages, and presenting role-aware operational views and adaptive depletion forecasts.

### Primary Architectural Goals
| Goal | Target | How AeroDose Achieves It |
|---|---|---|
| **Offline resilience** | Zero data loss across multi-day Wi-Fi outages | 10-byte bit-packed LittleFS ring buffer (60,000 slots = 3.47 days @ 5 s, 20.8 days @ 30 s) + idempotent batch replay |
| **Two-way control** | Pause/resume logging & swap labels from UI | Server echoes `logging_enabled`, `cylinder_name`, and `server_unix_ts` on every POST and `/api/v1/ping` |
| **Honest estimation** | Never fabricate LPG remaining or burn rate | `est_lpg_kg` and ETAs are suppressed when `tare_weight_kg` is `NULL`; `is_simulated` tracked end-to-end |
| **Adaptive forecasting** | React to burn shifts without diluting or spiking | Split-half homogeneity checks pick widest contiguous steady window (`15 min → Full segment`) |
| **Fast, low-footprint UI** | Instant local/mobile loads | WebP assets (-82% vs JPG/PNG), gzip compression, 7-day immutable static caching, ETag/`304` JSON polling, service worker |
| **Simplicity & auditability** | Easy to inspect, test, and evolve | Zero-ORM SQLite (WAL) + ML-ready CSV + stdlib `unittest` suite |

---

## 2. System Context & Architecture

```mermaid
flowchart LR
    subgraph Edge["Edge Layer (Per Cylinder)"]
        LC["Load Cell + HX711<br/>(50 kg Wokwi / field rated)"]
        ESP["ESP32 AeroChip<br/>(median filter, NTP, backoff)"]
        FLASH["LittleFS Ring Buffer<br/>(60,000 × 10 B + CRC-8)"]
        BLE["BLE Phone Bridge<br/>(Phase 2 stub)"]
        LC --> ESP
        ESP <--> FLASH
        ESP -.fallback.-> BLE
    end

    subgraph Sim["Simulation Layer"]
        VRS["Virtual Restaurant CLI<br/>(3 stations, meal curves)"]
        KUI["Browser Kitchen UI<br/>(/kitchen)"]
    end

    subgraph Backend["AeroDose Backend (Flask App Factory)"]
        API["REST API + Auth/RBAC<br/>(server.py, auth.py)"]
        ING["TelemetryStore<br/>(validate, dedup, cache)"]
        PRED["Prediction Engine<br/>(prediction.py)"]
        DASH["Dashboard Service<br/>(dashboard_service.py)"]
        API --> ING
        API --> DASH
        DASH --> PRED
    end

    subgraph Storage["Persistence Layer"]
        DB[("SQLite WAL<br/>data/aerodose.db")]
        CSV[("ML-Ready CSV<br/>aerodose_measurements.csv")]
    end

    subgraph Clients["Client Layer"]
        OWN["Owner Console<br/>(/, /registry)"]
        CUS["Customer Portal<br/>(/, QR + OTP reset)"]
        PWA["Mobile App PWA<br/>(/app, Android auto-route)"]
        GHP["GitHub Pages<br/>(docs/index.html)"]
    end

    ESP -->|"HTTPS/HTTP JSON<br/>POST /measurements, /batch, GET /ping"| API
    BLE -.relay.-> API
    VRS -->|"is_simulated: true"| API
    KUI -->|"is_simulated: true"| API

    ING --> DB
    ING --> CSV
    DASH --> DB
    API --> DB

    OWN <-->|"HMAC Cookie + ETag/gzip"| API
    CUS <-->|"HMAC Cookie + ETag/gzip"| API
    PWA <-->|"SW cache + Camera QR"| API
    GHP -.launcher.-> API
```

---

## 3. Core Data & Control Flows

```mermaid
sequenceDiagram
    autonumber
    participant C as AeroChip / Simulator
    participant S as AeroDose API
    participant T as TelemetryStore
    participant D as SQLite + CSV
    participant U as Owner / Customer UI

    Note over C,S: Normal Live Telemetry Path
    C->>S: POST /api/v1/measurements (X-AeroChip-Key, unix_ts, gross_mass_kg)
    S->>T: ingest_records()
    T->>D: ensure_chip_online() -> update last_seen_at
    T->>T: Validate, compute IST ML features, dedup check
    T->>D: INSERT measurements + append CSV + invalidate TTL cache
    S-->>C: 200 {status: "ok", logging_enabled, cylinder_name, server_unix_ts}

    Note over C,D: Outage & Idempotent Batch Replay
    C--xS: Wi-Fi down / HTTP timeout
    C->>C: Pack 10-byte record + CRC-8 -> LittleFS /ring.bin
    C->>S: POST /api/v1/measurements/batch (20 records, source="replayed")
    T->>T: Skip keys already in SEEN_KEYS (idempotent)
    T->>D: Persist only unseen records
    S-->>C: 200 {saved: N, duplicates: M}

    Note over U,C: Two-Way Remote Pause / Resume
    U->>S: POST /api/v1/portal/chips/{id}/toggle-logging
    S->>D: logging_enabled = 0
    C->>S: GET /api/v1/ping?aerochip_id={id}
    S-->>C: 200 {status: "paused", logging_enabled: false}
    Note over C: Stops reading uploads; keeps polling /ping
```

---

## 4. Deployment Topologies

| Environment | Topology | Key Config |
|---|---|---|
| **Local Demo / Bench** | `server.py` on `127.0.0.1:5000` + Wokwi Private Gateway (`host.wokwi.internal:5000`) + Virtual Restaurant CLI | `AERODOSE_ALLOW_DEMO_RESET=1`, `AERODOSE_COOKIE_SECURE=0` |
| **External Demo Tunnel** | `ngrok http 5000` terminating TLS in front of local Flask server | `SERVER_BASE_URL=https://*.ngrok-free.dev`, `ngrok-skip-browser-warning` header |
| **Phase 2 Cloud Prod** | Reverse proxy (Nginx/Caddy TLS) → Gunicorn (`-w 2+`) → PostgreSQL/TimescaleDB (migrated from SQLite) + managed SMTP + MQTT/HTTPS ingest | Persistent `AERODOSE_SESSION_SECRET`, `AERODOSE_COOKIE_SECURE=1`, `AERODOSE_ALLOW_DEMO_RESET=0`, Root CA pinning on ESP32 |

---

## 5. Failure Modes & Resilience (FMEA)

| Failure Mode | Impact | Current Mitigation | Phase 2 Upgrade |
|---|---|---|---|
| **Wi-Fi / ISP outage** | Live telemetry stops | 60,000-slot LittleFS ring buffer + exponential backoff + batch replay | BLE GATT phone bridge fallback |
| **Duplicate retry packet** | Double-counted rows | Idempotency tuple `(aerochip_id, boot_count, seq, measured_at)` loaded from SQLite + CSV on boot | Unique DB index constraint |
| **Server crash / restart** | In-memory counters lost | Counters hydrated from SQLite `measurements` & `server_stats` on boot | External metrics store / Prometheus |
| **Clock unsynced or drifted** | Bad burn-rate slopes | `time_synced` flag kept honest (`UNSYNCED_<uptime>s`); `clock_drift_s` tracked server-side; non-destructive drift warnings | NTP stratum monitoring + server-offset option |
| **Corrupted flash record** | Stuck replay queue | Per-record CRC-8/SMBUS; corrupt slots skipped & popped so queue never wedges | A/B ping-pong ring header |
| **Sensor spike / hang** | False ETA or flatline | 5-sample median filter, `NOISY_SPREAD_KG`, `STUCK_LIMIT`, `STEP_CHANGE` flags | Hardware calibration curve & temperature compensation |
| **Missing cylinder tare** | Misleading LPG % | `est_lpg_kg` left empty, ETA displays `"Set tare"`, insight alert raised | Guided tare-entry workflow during QR onboarding |

---

## 6. Capacity & Sizing Estimates

| Metric | Calculation | Result |
|---|---|---|
| **Flash ring per chip** | `60,000 × 10 B` | **`600 KB`** (fits in 1.375 MB LittleFS partition) |
| **Offline autonomy @ 5 s / 30 s / 60 s** | `60,000 × interval` | **`3.47 d` / `20.8 d` / `41.7 d`** |
| **SQLite rows/chip/year @ 30 s** | `365 × 24 × 120` | **`1.05 M rows/yr`** (~120–160 MB/chip/yr uncompacted) |
| **HTTP ingest payload** | Single JSON reading | `~310 B` live (~1.8 MB/day/chip @ 15 s) |
| **Dashboard JSON payload (gzipped)** | 4 chips + 120 series pts | **`~5.5 KB`** (`0 B` body on `304 Not Modified`) |
