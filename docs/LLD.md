# AeroDose — Low-Level Design (LLD)

> Complements [`docs/HLD.md`](HLD.md). Reflects the exact modular implementation as of **2026-12-30**.

---

## 1. Backend Module Architecture (`server/`)

Acyclic layered dependency graph — zero circular imports:

```mermaid
flowchart TD
    SRV["server.py<br/>Flask App Factory + Routes + HTTP Hooks"]
    AUTH["auth.py<br/>HMAC Cookies, RBAC, Android Detect"]
    DASH["dashboard_service.py<br/>Owner Aggregation + Insights"]
    TEL["telemetry.py<br/>TelemetryStore, Dedup, CSV, TTL Cache"]
    PRED["prediction.py<br/>Pure Adaptive OLS Engine"]
    REG["registry.py<br/>SQLite WAL Persistence"]
    CFG["config.py<br/>Env Config, Paths, Logging"]

    SRV --> AUTH
    SRV --> DASH
    SRV --> TEL
    SRV --> PRED
    SRV --> REG
    SRV --> CFG
    AUTH --> CFG
    AUTH --> REG
    DASH --> TEL
    DASH --> PRED
    TEL --> REG
    TEL --> CFG
```

### Lock-Ordering Invariant (Deadlock Prevention)
- **Rule:** Never acquire `registry._lock` while holding `telemetry.lock` on read/aggregation paths.
- `dashboard_service.build_dashboard_payload()` executes **all SQLite reads first** (outside `store.lock`), then briefly snapshots `recent_rows`, `chip_last_seen`, and `stats` under `store.lock`.
- `telemetry.ingest_records()` validates/deduplicates under `store.lock` and flushes CSV appends in one batch write per HTTP call.

---

## 2. Database Schema & Indexing (`data/aerodose.db`)

SQLite **3.51.2** in `WAL` mode with tuned per-connection pragmas:
- `PRAGMA synchronous = NORMAL;` (safe against application crashes in WAL mode; significantly faster commits than `FULL`)
- `PRAGMA temp_store = MEMORY;`
- `PRAGMA cache_size = -8000;` (~8 MB page cache)
- `PRAGMA busy_timeout = 10000;` (10 s contention window)
- Managed via `@contextmanager _connect()` which always commits/rolls back **and explicitly closes** the connection.

```mermaid
erDiagram
    users ||--o{ aerochips : "owns (owner_email)"
    users ||--o{ password_reset_tokens : "requests (email)"
    aerochips ||--o{ measurements : "emits (aerochip_id)"

    users {
        TEXT user_id PK
        TEXT name
        TEXT initials
        TEXT email UK
        TEXT role "owner | customer"
        TEXT password_hash "scrypt$salt$dk"
        TEXT created_at "IST ISO-8601"
    }

    aerochips {
        TEXT aerochip_id PK
        TEXT chip_name
        TEXT chip_key
        TEXT owner_email
        TEXT cylinder_name
        REAL tare_weight_kg "NULL or 0..250"
        INTEGER logging_enabled "0 | 1"
        TEXT removed_at "nullable soft-remove"
        TEXT undo_until "7-day restore window"
        TEXT previous_owner_email
        TEXT created_at
        TEXT last_seen_at
    }

    measurements {
        INTEGER id PK
        TEXT received_at_utc "legacy col name; IST +05:30 value"
        TEXT measured_at
        INTEGER unix_ts "UTC epoch seconds"
        INTEGER time_synced "0 | 1"
        TEXT aerochip_id
        TEXT cylinder_name
        REAL gross_mass_kg
        REAL tare_weight_kg
        REAL est_lpg_kg
        REAL sample_spread_kg
        TEXT quality "OK_STABLE | OK_NOISY | STEP_CHANGE | ..."
        TEXT source "live | replayed"
        TEXT transport "wifi | virtual_sim | ble_bridge"
        INTEGER rssi_dbm
        INTEGER seq
        INTEGER boot_count
        INTEGER queue_depth
        INTEGER dropped_count
        INTEGER is_simulated "0 | 1"
        INTEGER login_ok "0 | 1"
        INTEGER clock_drift_s
        TEXT clock_status "ok | drift_warn | delayed_replay | unsynced"
    }

    server_stats {
        TEXT key PK
        INTEGER value
    }

    password_reset_tokens {
        INTEGER id PK
        TEXT email
        TEXT code_hash "scrypt$salt$dk"
        TEXT created_at
        TEXT expires_at "15 min TTL"
        INTEGER used "0 | 1"
    }

    app_settings {
        TEXT key PK
        TEXT value
    }
```

### Secondary Indexes (Implemented)
| Index | Columns | Accelerates |
|---|---|---|
| `idx_meas_chip_ts` | `measurements(aerochip_id, unix_ts DESC, id DESC)` | Per-chip history, dashboard/portal batch reads (`SEARCH ... USING INDEX`, no temp B-tree) |
| `idx_meas_unix_ts` | `measurements(unix_ts)` | Orange calendar single-day drilldowns (`[ts_start, ts_end)`) |
| `idx_meas_source` | `measurements(source)` | Persistent `replayed` count hydration on startup |
| `idx_chips_owner` | `aerochips(lower(owner_email), removed_at)` | Customer portal authorized chip listing |
| `idx_reset_email_active` | `password_reset_tokens(lower(email), used, expires_at)` | Active reset-code verification |

---

## 3. Binary Flash Record Specification (`PackedRecord` — 10 Bytes)

Implemented in `firmware/aerochip/src/storage_pack.cpp` using explicit shifts/masks (never C++ bitfields) for ABI portability:

| Bytes | Width | Bits | Field | Encoding |
|---|---|---|---|---|
| `0..3` | `uint32 LE` | `[29:0]` | `ts_delta` | Seconds since `2026-01-01T00:00:00Z` (~34 yrs) or boot uptime |
| `0..3` | — | `[30]` | `time_synced` | `1` = valid NTP UTC, `0` = uptime fallback |
| `0..3` | — | `[31]` | `is_simulated` | `1` = simulated/Wokwi, `0` = physical hardware |
| `4..6` | `uint24 LE` | `[13:0]` | `mass_enc` | `round((gross_kg + 5.00) * 100)` (`-5.00 .. +158.83 kg`, `0.01 kg` step) |
| `4..6` | — | `[16:14]` | `quality` | `QualityCode` enum (`0..7`) |
| `4..6` | — | `[23:17]` | `rssi_enc` | `0` = offline, `1..127` = `-dBm` magnitude |
| `7..8` | `uint16 LE` | `[15:0]` | `seq16` | `seq & 0xFFFF` (unambiguous since `RING_MAX_RECORDS = 60,000 < 65,536`) |
| `9` | `uint8` | `[7:0]` | `crc8` | `CRC-8/SMBUS` (`poly = 0x07, init = 0x00`) over bytes `0..8` |

Sequence reconstruction on unpack:
```text
fullSeq = (refNextSeq & 0xFFFF0000) | seq16
if fullSeq >= refNextSeq and refNextSeq >= 0x10000:
    fullSeq -= 0x10000
```

---

## 4. Adaptive-Timeframe Probabilistic Engine (`server/prediction.py`)

Pure function `compute_probabilistic_prediction(rows, tare)`:
1. **Chronological sort:** Sort by `(0 if unix_ts else 1, int(unix_ts or 0))` to defend against out-of-order replay packets.
2. **Swap/refill segmentation:** Slice strictly after the latest `STEP_CHANGE` **or** implicit upward jump `Δmass ≥ +1.5 kg`.
3. **Candidate windows:** `15 min`, `30 min`, `1 hr`, `2 hr`, `4 hr`, `6 hr`, `Full segment` (requiring `≥ 4` valid synced samples and `≥ 5 min` span).
4. **OLS consumption slope:** For window points `(t_i [hr], m_i [kg])`:
   $$\hat{r} = -\frac{\sum (t_i - \bar{t})(m_i - \bar{m})}{\sum (t_i - \bar{t})^2}, \quad \text{SE}(\hat{r}) = \sqrt{\frac{\text{SSE} / (n - 2)}{S_{xx}}}$$
5. **Split-half regime homogeneity:** Split window at `mid = n // 2` (when `n ≥ 6`). Flag non-homogeneous if `max(r₁, r₂) > 0.08` and `|r₁ - r₂| > max(0.08, 0.45 * max(r₁, r₂))`.
6. **Contiguous prefix selection:** Walk outward from the **shortest** valid window and **stop at the first non-homogeneous window** so stale idle hours never dilute a newly active burn.
7. **P10 / P50 / P90 interval (`z = 1.2816`, 80% central band):**
   $$\text{margin} = \max\big(0.14\hat{r},\ \min(0.70\hat{r},\ 1.2816 \cdot \max(\text{SE}, 0.08\hat{r}))\big)$$
   $$t_{P10} = \frac{m_{\text{rem}}}{\hat{r} + \text{margin}}, \quad t_{P50} = \frac{m_{\text{rem}}}{\hat{r}}, \quad t_{P90} = \frac{m_{\text{rem}}}{\max(0.015,\ 0.30\hat{r},\ \hat{r} - \text{margin})}$$

---

## 5. REST API Contract Summary

| Method & Path | Auth | Purpose |
|---|---|---|
| `GET /api/v1/ping?aerochip_id=...` | Device key header | Two-way paused-chip heartbeat + `server_unix_ts` |
| `POST /api/v1/measurements` | Device key (soft) | Single reading ingest, auto-register, dedup |
| `POST /api/v1/measurements/batch` | Device key (soft) | Idempotent batch replay (flash queue flush) |
| `POST /data` | Legacy | v0 single-reading compatibility endpoint |
| `POST /api/v1/portal/login` | Public | User (initials/name/email + pw) or Chip (`id + key`) login |
| `POST /api/v1/portal/logout` | Cookie | Clears session cookie |
| `GET /api/v1/portal/data` | Cookie | Authorized chips + histories + probabilistic forecasts (`ETag`) |
| `POST /api/v1/portal/chips/add` | User | Pairs chip to profile via `id + key` |
| `POST /api/v1/portal/chips/{id}/remove` | User | Soft-remove with 7-day undo window |
| `POST /api/v1/portal/chips/{id}/undo-remove` | User | Restores soft-removed chip |
| `POST /api/v1/portal/chips/{id}/toggle-logging` | Authorized | Flips `logging_enabled` |
| `POST /api/v1/portal/chips/{id}/swap-cylinder` | Authorized | Updates `cylinder_name` & validated `tare_weight_kg` |
| `POST /api/v1/portal/change-password` | User | Changes password after verifying current `scrypt` hash |
| `POST /api/v1/portal/forgot-password` | Public | Generates 15-min hashed 6-digit OTP (`demo_code` gated by env) |
| `POST /api/v1/portal/reset-password` | Public | Consumes single-use OTP & updates password |
| `GET /api/v1/dashboard` | Owner | Full fleet snapshot, user links, insights, series (`ETag` + TTL) |
| `GET/POST /api/v1/aerochips` | Owner | List / create AeroChips |
| `PATCH/DELETE /api/v1/aerochips/{id}` | Owner | Update / delete AeroChip |
| `POST /api/v1/aerochips/{id}/toggle-logging` | Owner | Owner-side pause/resume |
| `GET/POST /api/v1/users` | Owner | List / create AeroUsers |
| `GET /api/v1/calendar/days` | Cookie | SQL `GROUP BY` heatmap counts (`ETag`) |
| `GET /api/v1/calendar/readings` | Cookie | Chronological rows for one `YYYY-MM-DD` date |
| `GET/POST /api/v1/settings/font-theme` | Public GET / Owner POST | Global editorial font pairing (`ETag`) |
| `GET /api/v1/status` | Public | Server stats & file paths |
| `GET /api/v1/csv` | Owner | Download ML-ready CSV export |
| `GET /`, `/app`, `/kitchen`, `/registry` | Role-routed | Web UIs (Android auto-routes `/` → `/app`, `?desktop=1` overrides) |

---

## 6. Security LLD
- **Passwords & OTPs:** Salted `scrypt(n=16384, r=8, p=1)` compared with `hmac.compare_digest`.
- **Sessions:** `base64url(json) + "." + hmac_sha256(key, b64)` in `HttpOnly`, `SameSite=Lax`, optional `Secure` (`AERODOSE_COOKIE_SECURE=1`) cookie.
- **Input validation:** `ID_RE`, `EMAIL_RE`, `_validate_tare_kg` (finite `0..250`), strict `YYYY-MM-DD` date regex, `tz_offset` clamped `[-720, +840]`, `jsonEscape()` in firmware JSON serialization, `esc()` in `kitchen.html`.
- **HTTP defensive headers:** `X-Content-Type-Options: nosniff`, `Referrer-Policy: strict-origin-when-cross-origin`.

---

## 7. Optimization Matrix (Measured on `data/aerodose.db`, 1,983 rows, SQLite 3.51.2)

| Optimization | Before | After | Status |
|---|---|---|---|
| **Per-chip history query plan** | `SCAN measurements` + `USE TEMP B-TREE FOR ORDER BY` | `SEARCH measurements USING INDEX idx_meas_chip_ts (aerochip_id=?)` | **Implemented & verified** |
| **Multi-chip history batch read (4 chips)** | `2.22 ms/refresh` (4 connections + full scans) | **`0.86 ms/refresh` (2.58× faster**, 1 conn, `O(chips × 80)`) | **Implemented & verified** |
| **Calendar heatmap aggregation** | `4.17 ms/call` (full fetch + Python parse) | **`1.18 ms/call` (3.53× faster**, SQL `GROUP BY` returning `O(days)`) | **Implemented & verified** |
| **SQLite connection lifecycle** | Unclosed connections (`ResourceWarning`) | `@contextmanager` always closes + `synchronous=NORMAL`, 8 MB cache | **Implemented & verified** |
| **Polled JSON bandwidth** | Full re-send on every poll | `ETag` (`blake2b`) → **`304 Not Modified` (0 B body)** | **Implemented & verified** |
| **Asset & JSON wire compression** | Uncompressed | Gzip level 5 + WebP media (-82%) + 7-day static cache | **Implemented & verified** |
| **Dashboard TTL cache** | Recompute every poll | `1.5 s` TTL cache invalidated on every mutation | **Implemented & verified** |
| **A/B ring header + async flush** | `remove()`→`rename()` window; blocking flush | Dual-slot ping-pong header + 1 batch/tick async flush | **Phase 2 roadmap** |
| **TimescaleDB / Postgres migration** | Single-node SQLite | Time-partitioned hypertables + pooled connections | **Phase 2 roadmap** |
| **Incremental `RECENT_ROWS` cache** | Hydrate 500 rows on startup | Redis / shared pub-sub across multi-worker Gunicorn | **Phase 2 roadmap** |

> *Note on `get_recent_measurements_batch` design decision:* We initially benchmarked a `ROW_NUMBER() OVER (PARTITION BY ...)` window query (`2.24 ms/refresh`), confirmed SQLite could not short-circuit `LIMIT 80` per partition, and replaced it with a single-connection indexed `LIMIT` loop (**`0.86 ms/refresh`**).
