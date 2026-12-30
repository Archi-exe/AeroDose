# AeroDose Changelog

> **Rule:** Update this file on **every** change made to the repository — record the date, what changed, which files were touched, and **why** the change was made. Keep entries newest-first.

---

## [2026-12-30] — Virtual kitchen data reset, live clock sync & timezone picker

### Added
- `server/server.py`: added `POST /api/v1/kitchen/reset` to delete only virtual kitchen telemetry (`tandoor-01`, `fryer-02`, `reserve-03`) from SQLite & CSV and rebuild in-memory caches while preserving `meow00` and station metadata.
- `server/static/kitchen.html`:
  - Added timezone selector (`#kitchenTz`) defaulting to **IST (`Asia/Kolkata`, `+05:30`)** with UTC, London, New York, Los Angeles, Dubai, Singapore, Tokyo, and Browser Local options, synced cross-tab via `localStorage["ad_tz"]`.
  - Always displays an IST reference line whenever viewing another timezone.
  - Added **Sync Clock** button and **Reset Kitchen Data** button wired to `/api/v1/kitchen/reset`.

### Changed
- `server/static/kitchen.html`: changed default simulation speed from `60×` to **`1×` (real-time wall clock)**, added a live 1-second clock ticker (updates even while streaming is paused), locked `simEpochSec` to real time at `1×`, and showed minute drift when fast-forwarding.
- Local runtime cleanup: deleted 2,175 virtual kitchen rows from `data/aerodose.db` and `data/aerodose_measurements.csv` (preserving `meow00`: 87 DB rows) and removed the stale `data/models/aerodose_ml.pkl`.

### Why
- User requested resetting virtual kitchen data, syncing the simulator to the real clock, and showing IST with selectable timezone options.

## [2026-12-30] — Implemented ML-assisted LPG consumption forecasting backend & live UI

### Added
- `server/ml_forecast.py`: causal 15-minute median-resampled feature pipeline (`hour_sin/cos`, `dow_sin/cos`, `is_weekend`, `lag_rate_prev`, `roll_rate_1h`, `roll_rate_3h`), outlier/refill filtering, strict 80/20 chronological holdout evaluation against constant-mean baseline for **Ridge Regression**, **HistGradientBoostingRegressor**, and **RandomForestRegressor**, recursive `6h`/`24h`/`7d` forecasting, optional dependency fallback (`ML_AVAILABLE`), and `--train` / `--status` CLI.
- `server/requirements-ml.txt`: optional `numpy` & `scikit-learn` dependencies (base server & CI remain Flask-only).
- `tests/test_ml.py`: unit & API tests covering causal resampling, refill filtering, sparse-chip gating, full train/predict flow, missing-tare honesty, extrapolation flags, and RBAC.

### Changed
- `server/server.py`: added `GET /api/v1/ml/status`, `GET /api/v1/ml/predict` (ownership-checked), and `POST /api/v1/ml/train` (owner-only).
- `server/static/portal.html`: wired the **ML-Assisted Prediction** card directly to `/api/v1/ml/predict` with live model/horizon selectors, `<canvas>` forecast sparkline, holdout `MAE`, `vs Baseline %`, simulated/extrapolation notes, and honest `Events (Pending)` label.
- `server/static/dashboard.html`: added **ML Forecasting Models** comparison table and **Retrain Models** button under **Telemetry & Storage**.
- `.gitignore`: excluded `data/models/` trained artifacts.
- `README.md`: updated implementation status table for ML forecasting.

### Why
- User requested implementing the ML forecasting model previously scaffolded as a frontend placeholder.

## [2026-12-30] — Implemented Matter Bridge layer, vendor cluster 0xFFF1FC01, API & ESP32 scaffold

### Added
- `server/matter_bridge.py`: maps AeroChips to Matter 1.4/1.5 bridged endpoints (`BridgedDeviceBasicInformation 0x0039`, `OnOff 0x0006` mapped strictly to `logging_enabled`, vendor cluster `0xFFF1FC01` with CSA test VID `0xFFF1`). Never fabricates `tareWeightGrams` / `estLpgGrams` when tare is unknown.
- `matter/bridge.mjs` & `matter/package.json`: runnable Node.js Matter Bridge using `@matter/main` (`AggregatorEndpoint` + `BridgedDeviceBasicInformationServer` + `OnOffPlugInUnitDevice`), plus zero-dependency `--dry-run` mode and two-way `OnOff` → `logging_enabled` sync.
- `firmware/aerochip/include/matter_adapter.h` & `src/matter_adapter.cpp`: compile-time-gated (`ENABLE_MATTER=0`) native ESP32 Matter-over-Wi-Fi scaffold for future ESP-IDF + `esp-matter` hardware builds.
- `docs/MATTER.md`: cluster mapping, `fish` quickstart, and honest ESP32-WROOM vs ESP32-C6 notes.
- `tests/test_matter.py`: unit & API tests for deterministic endpoints, missing-tare honesty, RBAC / `X-Matter-Token` auth, and two-way logging toggles.

### Changed
- `server/server.py`: added `GET /api/v1/matter/state` and `POST /api/v1/matter/endpoints/<id>/logging` (owner session or `X-Matter-Token`).
- `server/static/dashboard.html`: added **Matter Bridge Endpoints** panel inside the **Telemetry & Storage** tab.
- `firmware/aerochip/include/config.h`: added `#define ENABLE_MATTER 0`.
- `.gitignore`: excluded `matter/node_modules/` and `matter/.matter-storage/`.
- `.env.example` & `README.md`: documented `AERODOSE_MATTER_*` vars and linked `docs/MATTER.md`.

### Why
- User requested implementing Matter integration; delivered an immediately runnable laptop Matter Bridge (works today with Wokwi + Virtual Kitchen) plus an honest native ESP32 scaffold.

## [2026-12-30] — Fixed infinite login redirect loop caused by 7-day HTML caching

### Fixed
- `server/server.py`:
  - Removed global `SEND_FILE_MAX_AGE_DEFAULT = 604800` (set to `0`) so `send_file()` on role-routed HTML pages (`/`, `/registry`, `/kitchen`, `/app`) never inherits a 7-day cache header while `/brand/` and `/static/` keep explicit 7-day caching.
  - Explicitly overwrote `Cache-Control: private, no-store, max-age=0, must-revalidate` (plus `Pragma: no-cache`, removing `Expires`) for all `text/html` responses in `optimize_http_response()`. Previously `setdefault()` preserved Flask's 7-day header, causing browsers to serve stale `portal.html` after owner login and bounce infinitely on `/`.
- `server/static/portal.html`: added a one-shot `sessionStorage` loop guard + cache-busting query (`/?_r=<ts>`) on the owner redirect so even a pre-cached page breaks out cleanly.
- `tests/test_api.py`: upgraded response header test to assert `no-store` (and no `604800`) on `GET /`.

### Why
- User hit an infinite loading loop when signing in because the browser served a 7-day cached `portal.html` on `/` instead of fetching `dashboard.html`.

## [2026-12-30] — Changed license from MIT to Proprietary (All Rights Reserved)

### Changed
- `LICENSE`: replaced MIT License with Proprietary — All Rights Reserved terms prohibiting copying, modification, distribution, or use without written permission.
- `README.md`: updated badge, file tree comment, and License section to match.

### Why
- AeroDose is a proprietary product; user requested preventing others from using or redistributing the code.

## [2026-12-30] — Removed unused brand media & dead banner CSS variables

### Removed
- Deleted 21 unreferenced/superseded assets under `docs/brand/` and `docs/brand/media/` (`2.5 MB → 284 KB`, **-89%**), preserving all actively rendered icons, PWA icons, README lockup, and 5 WebP login banners.
- Removed 22 unused `--hero-banner`, `--cyl-banner`, `--hero-ink`, and `--hero-sub` declarations from `server/static/aerodose-theme.css`.

### Why
- Eliminate dead assets and redundant CSS variables identified during the repository audit before pushing to `origin main`.

## [2026-12-30] — Added HLD/LLD engineering docs and verified SQLite/HTTP optimizations

### Added
- `docs/HLD.md`: system architecture flowchart, two-way telemetry/outage/pause sequence diagram, deployment topologies, FMEA failure matrix, and capacity estimates.
- `docs/LLD.md`: backend module graph, lock-ordering invariant, SQLite ER diagram + index spec, 10-byte `PackedRecord` binary layout, prediction engine math, REST API contract, security LLD, and measured optimization benchmarks.
- `server/registry.py` (`get_recent_measurements_batch`): single-connection indexed `LIMIT` batch fetch (benchmarked **1.95× faster** than both `N+1` connections and `ROW_NUMBER()` window scans on SQLite 3.51.2).

### Changed
- `server/registry.py`: added 5 secondary indexes (`idx_meas_chip_ts`, `idx_meas_unix_ts`, `idx_meas_source`, `idx_chips_owner`, `idx_reset_email_active`), WAL performance pragmas (`synchronous=NORMAL`, `temp_store=MEMORY`, `cache_size=-8000`, `busy_timeout=10000`), index-friendly `ORDER BY unix_ts DESC, id DESC`, and pushed `get_activity_calendar()` bucketing into SQL `GROUP BY` (**4.17 ms → 1.18 ms**, **3.53× faster**).
- `server/dashboard_service.py` & `server/server.py` (`portal_data`): switched to `get_recent_measurements_batch()`.
- `server/server.py` (`optimize_http_response`): added `blake2b` `ETag` / `If-None-Match` → `304 Not Modified` negotiation on polled JSON endpoints (`/api/v1/dashboard`, `/api/v1/portal/data`, `/api/v1/calendar/days`, `/api/v1/settings/font-theme`).
- `tests/test_registry.py` & `tests/test_api.py`: added tests for `get_recent_measurements_batch()` and `ETag`/`304` handling.
- `README.md`: linked `docs/HLD.md` and `docs/LLD.md` in top navigation.

### Why
- User requested formal HLD and LLD designs plus engineering optimizations backed by real measurements.

## [2026-12-30] — Full repository audit, GitHub standards, backend modularization, tests & bug fixes

### Added
- GitHub community & CI hygiene: `LICENSE` (MIT), `CONTRIBUTING.md`, `SECURITY.md`, `CODE_OF_CONDUCT.md`, `.env.example`, `.github/ISSUE_TEMPLATE/{bug_report.yml,feature_request.yml,config.yml}`, `.github/pull_request_template.md`, `.github/workflows/ci.yml`.
- Modular backend packages (`server/`):
  - `server/config.py`: centralized env configuration, paths, constants, CSV schema, and rotating `logging` setup.
  - `server/prediction.py`: pure, zero-I/O adaptive-timeframe OLS probabilistic forecast module.
  - `server/auth.py`: HMAC-SHA256 session cookies (`AERODOSE_COOKIE_SECURE` support), RBAC guards, Android detection.
  - `server/telemetry.py`: `TelemetryStore` encapsulating thread-safe ingest, deduplication, CSV migration/append, and TTL cache.
  - `server/dashboard_service.py`: lock-safe owner dashboard aggregation (fetches SQLite outside `store.lock`) and honest operational insights.
- Automated test suite (`tests/` — stdlib `unittest`, zero extra dependencies): `test_prediction.py` (9 tests), `test_registry.py` (6 tests), `test_api.py` (5 tests).

### Changed
- `server/server.py`: refactored from 1,627-line monolith into a clean 781-line Flask `create_app()` factory preserving all endpoints and module-level compatibility aliases; added `X-Content-Type-Options: nosniff`, `Referrer-Policy`, `AERODOSE_ALLOW_DEMO_RESET` gate, and startup security notices.
- `server/registry.py`: converted `_connect()` to a `@contextmanager` that always commits/rolls back and closes SQLite connections (fixed Python 3.14 `ResourceWarning` connection leaks); added `_validate_tare_kg()` (`NaN`/`inf`/range guard).
- `simulator/virtual_restaurant.py`: replaced bare `print()` calls with structured `logging`.
- `firmware/aerochip/`:
  - `src/time_sync.cpp`: fixed `(time_t)-1` unsigned cast bug falsely marking unsynced clocks as year 2106; reused `TIMEZONE_SUFFIX` from `config.h`; added file header comments.
  - `src/sensor_hx711.cpp`: guarded `CALIBRATION_FACTOR == 0` and single-sample timeouts (`got < 2` -> `QUALITY_OK_NOISY`); added file header comments.
  - `src/storage_pack.cpp`: guarded `isfinite(gross_mass_kg)` before `lroundf()`; added file header comments.
  - `src/storage_queue.cpp`: checked `saveHeaderAtomic()` return value and fixed short-read log off-by-one slot index; added file header comments.
  - `src/main.cpp`: fixed `millis()` rollover-safe LED timer, checked `queueInit()`/`queuePush()` return values, and removed redundant `timeSyncPoll()`.
  - `src/transport_wifi.cpp`: added `jsonEscape()` helper to prevent malformed JSON from dynamic strings and added plain-HTTP `errorToString()` diagnostics; added file header comments.
  - `include/config.h`, `platformio.ini`, `wokwi.toml`: fixed stale comments and added header documentation.
- Frontend & PWA:
  - `server/static/sw.js`: bumped to `aerodose-app-v3`, synced precache URLs (`?v=10`/`?v=11`), switched `/app` to network-first, purged cached auth API snapshots on logout, and added offline JSON fallback.
  - `server/static/manifest.json`: split `"any"` and `"maskable"` icon entries per W3C spec.
  - `server/static/kitchen.html`: added `esc()` helper to prevent raw HTML injection in `log()` and `renderStations()`.
  - `server/static/app.html`: removed `user-scalable=no` for pinch-to-zoom accessibility.
  - `server/static/registry.html`: changed `!== null` to `!= null` for safe `undefined` handling.
  - `docs/index.html`: validated `http:`/`https:` scheme before `window.open()` on stored portal URL.
  - `server/static/aerodose-theme.js`, `aerodose-calendar.js`: added JSDoc module headers.
- `README.md`: rewritten accurately to match current modular architecture, PWA, Virtual Kitchen, CI badge, test suite, and honest prototype scope.

### Why
- User requested a full codebase audit, verification checklist, GitHub etiquette/standards alignment, proper logging, code comments, and modular file structure.

## [2026-12-30] — Moved Display Timezone selector from topbar into Profile tab

### Changed
- `server/static/dashboard.html`: moved `#tzSelect` from `.topbar-right` into the **Owner Profile** table (`Display Timezone` row).
- `server/static/portal.html`: moved `#tzSelect` from `.topbar-right` into the **Profile** table (`Display Timezone` row) replacing the static `#profTz` text cell, and updated the profile render line to sync `$("tzSelect").value = state.tz`.

### Why
- User asked to shift the timezone selector into the Profile tab to keep the topbar cleaner (matching the mobile app layout).

## [2026-12-30] — Fixed hardcoded `"Customer Account"` labels & added owner redirect guard in `portal.html`

### Changed
- `server/static/portal.html`:
  - Updated `sbRole` and `profRole` to render `"Owner Account"` when `session.role === "owner"` instead of hardcoding `"Customer Account"`.
  - Added a defensive redirect to `/` inside `loadData()` if an authenticated `owner` session ever loads `portal.html` (e.g. from cache).

### Why
- User asked why `Archi` appeared as a customer account; verified in `data/aerodose.db` that `Archi` (`AK`, `archi@aerodose.local`) already has `role = 'owner'`, while `archie` (spelled with an `e`) does not match any account (`401`). Fixed the misleading fallback labels in `portal.html`.

## [2026-12-30] — Added VS Code-style 300ms hover tooltip delay, warm chaining & entrance/exit animation

### Changed
- `server/static/aerodose-theme.js` (`initTooltips`):
  - Added `300 ms` hover intent delay (`HOVER_DELAY_MS = 300`, matching VS Code's default `editor.hover.delay`).
  - Added `300 ms` warm-page chaining (`WARM_WINDOW_MS = 300`) so moving between adjacent `[data-tip]` elements opens immediately without sluggish waiting.
  - Tracked pointer position while waiting, ignored internal child-node `mouseout` flicker, and dismissed cleanly on `mousedown`, `scroll`, and `Escape`.
- `server/static/aerodose-theme.css` (`#floatTip`):
  - Upgraded tooltip motion to a `160 ms` `cubic-bezier(0.22, 1, 0.36, 1)` ease-out entrance (`opacity: 0 → 1`, `translateY(6px) scale(0.96) → translateY(0) scale(1)`), faster `100 ms` exit, `0 ms` `.instant` override for warm chaining, and `prefers-reduced-motion` support.
- `server/static/app.html`, `dashboard.html`, `portal.html`, `registry.html`: bumped cache-busters to `aerodose-theme.css?v=10` and `aerodose-theme.js?v=11`.

### Why
- User noted hover description popups appeared immediately and requested the standard code-editor hover delay plus a smooth researched animation.

## [2026-12-30] — Auto-detect Android requests and redirect to Mobile App (`/app`)

### Changed
- `server/server.py`:
  - Added `is_android_request()` checking both `Sec-CH-UA-Platform` and `User-Agent` for Android.
  - Updated `GET /` (`root_page`) to automatically redirect Android browsers to `/app` (preserving query strings such as pairing params).
  - Added `?desktop=1` (sets `ad_prefer_desktop=1` cookie for 30 days) and `?mobile=1` (clears cookie and redirects to `/app`) overrides so users can switch views manually anytime.

### Why
- User requested auto-detecting Android devices and switching them straight to the Android/mobile web app (`/app`).

## [2026-12-30] — Fixed 3 real bugs in Probabilistic Prediction Engine & tightened live App↔Website sync

### Fixed
- `server/registry.py` (`get_recent_measurements`): switched query ordering from insertion `id DESC` to chronological `COALESCE(unix_ts, 0) DESC, id DESC` and sorted results by `unix_ts` so replayed/out-of-order packets no longer scramble slope regression or mix cylinders.
- `server/server.py` (`compute_probabilistic_prediction`):
  - Now sorts input readings chronologically by `unix_ts` and segments after **either** an explicit `STEP_CHANGE` **or** an implicit upward refill/swap jump (`≥ +1.5 kg`).
  - Changed window selection from `homo_windows[-1]` (which jumped **over** non-homogeneous regime breaks into stale diluted 6-hr data) to the **widest contiguous homogeneous prefix starting from the shortest valid window**, stopping immediately at the first shifting boundary.
- `server/server.py`: added `invalidate_dash_cache()` on every portal/chip mutation (`toggle-logging`, `swap-cylinder`, `add`, `remove`, `undo-remove`) and returned full `probabilistic` (`P10`/`P50`/`P90`/reason) per station in `GET /api/v1/dashboard` so Mobile App (`/app`) Owner mode matches Desktop exactly.
- `server/static/aerodose-theme.js` (`?v=10`), `app.html`, `sw.js` (`aerodose-app-v2`): added cross-tab `storage` sync for theme, mode, font theme, sidebar, and timezone so changes mirror instantaneously between open App & Website tabs.

### Why
- Diagnosing real `data/aerodose.db` telemetry exposed out-of-order rows scrambling `tandoor-01`, missing implicit `+6.13 kg` refill segmentation, and `fryer-02` selecting a diluted `0.56 kg/h` 6-hr window by skipping over its shifting `2 hr` window instead of tracking its active `1.17 kg/h` `1 hr` burn rate.

## [2026-12-30] — Built installable AeroDose Mobile App (PWA at `/app`) with Camera QR Scanner & Orange Calendar

### Added
- `docs/brand/app-icon-192.png` & `docs/brand/app-icon-512.png`: crisp maskable PWA app icons on pitch-black background.
- `server/static/manifest.json` & `server/static/sw.js`: standalone Web App Manifest + Service Worker (instant cache-first shell launch, network-first API with offline fallback).
- `server/static/app.html`: dedicated native-feeling mobile app UI featuring:
  - Full-screen mobile Login (exact vector `AeroDose` wordmark, Initials/Email + Chip Key + QR paste).
  - 5-tab bottom navigation (`Home`, `Charts`, `Scan`, `Devices`, `Profile`) with safe-area insets.
  - Hero LPG gauge ring, 2×2 KPI tiles, touch-friendly Cylinder cards (Pause/Resume, Swap bottom sheet, Charts jump).
  - Live **Camera QR Scanner** (`getUserMedia` + `BarcodeDetector` with manual URI fallback).
  - Touch-scrubbed spline charts + **Orange Activity Heatmap Calendar** (`aerodose-calendar.js`) + Probabilistic forecast band.
  - 7-day Undo Shelf, Theme Swatches, Timezone, Change Password, **Install App** prompt (`beforeinstallprompt`), and Owner Fleet mode support.
- `server/server.py`: added `GET /app`, `GET /manifest.json`, and `GET /sw.js` (`Service-Worker-Allowed: /`).

### Changed
- `server/static/dashboard.html`: added `Mobile App →` link in the sidebar Tools section.

### Why
- User requested a mobile app; because Node/npm are installed (no Flutter/Android SDK yet), an installable PWA delivers a real Android & iPhone home-screen app immediately with offline caching, QR camera scanning, and full parity with the backend — while keeping a clean upgrade path to Capacitor/React Native later for native BLE & Matter.

## [2026-12-30] — Added GitHub/LeetCode-style Orange Heatmap Calendar Date Picker for all graphs

### Added
- `server/registry.py` & `server/server.py`:
  - `get_activity_calendar()` & `get_measurements_for_date()` (timezone-aware IST/UTC/local bucketing).
  - `GET /api/v1/calendar/days` (per-date reading counts, active years, `max_count` for heatmap scaling) and `GET /api/v1/calendar/readings?date=YYYY-MM-DD` (role-scoped: owner sees any/all chips; customers strictly see their own).
- `server/static/aerodose-calendar.js` & orange heatmap styles in `server/static/aerodose-theme.css`: reusable calendar popup with Month/Year navigation, **5-level AeroDose orange intensity scale** (empty dates disabled), hover reading counts, legend (`Less [][][][][] More`), and 1-click **Back to Live Stream**.

### Changed
- `server/static/portal.html`: mounted calendar date picker in both **Home → Consumption Trend** and **Analysis → Chip History** headers.
- `server/static/dashboard.html`: mounted calendar date picker in **Overview → Live Mass Curve** header.
- `server/static/registry.html`, `portal.html`, `dashboard.html`: bumped theme assets to `?v=9`.

### Why
- User requested a GitHub/LeetCode-style orange activity calendar popup on every graph so users can browse historical days, months, and years only where records exist, colored darker/brighter by reading count.

## [2026-12-30] — Changed GitHub Pages default theme to light mode

### Changed
- `docs/index.html`: switched `initPagesMode()` default from `"dark"` to `"light"` (`localStorage.getItem(KEY) === "dark" ? "dark" : "light"`).

### Why
- User asked for the GitHub Pages site to default to light mode on first visit.

## [2026-12-30] — Added blue radial gradient spot behind Dose on GitHub Pages hero

### Changed
- `docs/index.html`: added `position: relative; isolation: isolate;` and a `::before` radial blue/cyan glow orb behind the `Dose` side of `.hero-lockup` matching the background orbs' dark falloff (softer tint in light mode).

### Why
- User asked for a blue gradient spot behind the `Dose` portion of the GitHub Pages wordmark similar to the other gradient orbs.

## [2026-12-30] — Lifted black stops of GitHub Pages Dose gradient to dark charcoal-grey

### Changed
- `docs/index.html`: lifted the black start/end stops of `.hero-wordmark .w-dose` from `#010101` / `#010102` / `#030302` to dark charcoal-grey (`#2b313a` / `#323945` / `#3a251c` / `#2b313a`) while keeping the cyan/blue/orange core stops unchanged.

### Why
- User asked for the black parts of the `Dose` gradient on the GitHub Pages hero wordmark to be slightly grey instead of pure black.

## [2026-12-30] — Added global loading animations (progress bar, slow-fetch pill, button spinners, boot ring & tab fade)

### Added
- `server/static/aerodose-theme.css` & `server/static/aerodose-theme.js`:
  - `#adProgress`: sleek `2.5px` top AeroDose cyan→orange progress bar automatically tracking non-polling `fetch()` requests (and the initial poll).
  - `#adLoaderPill`: frosted bottom-right `Loading… / Signing in… / Saving…` spinner pill shown whenever a request exceeds `220 ms` (prevents flicker on fast local responses).
  - `.btn.is-loading`: inline spinner auto-applied to form submit buttons during requests (`Sign in`, `Send Reset Code`, `Update Password`, `Add AeroDose`, `Save Changes`, etc.).
  - `#adBootSplash`: clean dual-color AeroDose loading ring fading smoothly out as soon as initial data resolves (with `900 ms` safety timeout).
  - `.skeleton` shimmer utility, `.page-view.active` smooth tab entrance fade, and subtle pulsing ring on `.conn-dot.online` (all `prefers-reduced-motion` safe).

### Changed
- `server/static/portal.html`, `dashboard.html`, `registry.html`: added `#adBootSplash`, hooked `AeroDoseTheme.hideBootSplash()` on initial load completion, and bumped theme assets to `?v=8`.

### Why
- User requested clear, polished loading feedback across the portals so actions, logins, and data fetches visibly show progress.

## [2026-12-30] — Matched GitHub Pages AeroDose wordmark & Dose gradient to login screen

### Changed
- `docs/index.html`:
  - Added `Plus Jakarta Sans:wght@600;700` to the Google Fonts stylesheet.
  - Updated `.hero-wordmark` and `.hero-wordmark .w-dose` to match `.login-wordmark-vec` from `server/static/portal.html` 1:1 (exact 18-stop pixel-sampled `Dose` gradient, `Plus Jakarta Sans` font, subtle white rim `-webkit-text-stroke` in dark mode, clean shadowless version in light mode).

### Why
- User asked to replace the overly dark `Dose` gradient on the GitHub Pages hero wordmark so it matches the crisp vector `AeroDose` wordmark on the login screen.

## [2026-12-30] — Restored split login position, floated standalone AeroDose logo above card & centered heading

### Changed
- `server/static/portal.html`:
  - Restored `.login-shell` (`minmax(360px, 0.96fr) 1.04fr`) and `.login-form-side` padding (`68px 18px 36px 28px`) to their original positions.
  - Moved `.login-brand-mini` (AeroDose icon + wordmark) outside `.login-panel` inside a new `.login-stack` column so it floats cleanly above the login box with no background fill (`38px` icon, `24px` serif text, `margin-bottom: 22px`).
  - Centered `.login-panel h2` and `.login-panel .sub`.

### Why
- User clarified they wanted the login box back in its original spot, the `Login` heading centered inside the card, and the AeroDose icon + text floating standalone centered above the card.

## [2026-12-30] — Larger balanced KPI & Analysis box typography in Customer Portal

### Changed
- `server/static/portal.html`: enlarged `.kpi-label` (`12.5px → 15px`, bolder & higher contrast), `.kpi-icon` (`28px → 32px`), `.kpi-value` (`30px → clamp(38px, 3vw, 48px)`, full-width flex `space-between` with `18px` baseline unit anchored neatly right), `.panel-title` (`14.5px → 16.5px`), and `.pred-cell` labels/values (`10.5px → 12px`, `19px → 26px`).

### Why
- User requested larger KPI headings (`Total Usable LPG`, `Active AeroChips`, etc.) and bigger, justified figures (`0 / 3`, `0.42 kg/hr`) that fill their boxes cleanly.

## [2026-12-30] — Centered Forgot Password link below Sign in button

### Changed
- `server/static/portal.html`: moved `.forgot-row` (`Forgot Password?`) below the `Sign in` button and `#loginErr`, centered it (`justify-content: center`), and increased spacing (`margin-top: 14px`).

### Why
- User asked to center `Forgot Password?` a little below the login button.

## [2026-12-30] — Centered login panel closer to middle & enlarged AeroDose wordmark/logo

### Changed
- `server/static/portal.html`:
  - Balanced `.login-shell` grid to `1fr 1fr` and shifted `.login-form-side` padding (`48px 20px 36px 64px`) to move the login panel closer to the center.
  - Enlarged `.login-wordmark-vec` from `clamp(62px, 6.2vw, 90px)` to `clamp(82px, 8.2vw, 124px)` (widened `.art-copy` to `max-width: 680px` so it stays on one line) and bumped `.login-brand-mini` icon/text (`26px → 32px`, `16px → 19px`).

### Why
- User asked to move the login card closer to the middle and make the AeroDose logo bigger.

## [2026-12-30] — Shifted login artwork fade gradient border further left

### Changed
- `server/static/portal.html`: shifted `.login-art-side::before` horizontal fade stops left from `0% / 12% / 24% / 38%` to `0% / 7% / 15% / 25%`.

### Why
- User asked to shift the border of the login image gradient a little further left.

## [2026-12-30] — Added subtle cyan/navy/orange dark-mode background gradient to portal

### Changed
- `server/static/aerodose-theme.css`:
  - Replaced the flat `#000000 !important` override on `[data-mode="dark"] .app-shell` with `var(--dash-bg)` (`background-attachment: fixed`) and set `.app-shell .main-area` to `transparent` so the gradient flows seamlessly behind cards.
  - Updated dark-mode `--dash-bg` to a very restrained layered gradient over pitch black using cyan (`0, 168, 243` at `8%`), blue/dark blue (`10, 56, 96`), navy/dark navy (`8, 28, 62`, `#030a18`, `#020712`), and a faint orange kiss (`255, 122, 47` at `5%`).
- `server/static/portal.html`, `server/static/dashboard.html`, `server/static/registry.html`: bumped `aerodose-theme.css` cache-buster from `?v=6` to `?v=7`.

### Why
- User noted the customer portal background had no gradient and asked for a very slight cyan/blue/dark-blue/navy/dark-navy gradient with a minimal touch of orange.

## [2026-12-30] — Recreated crisp vector AeroDose wordmark using exact sampled Dose RGB gradient

### Changed
- `server/static/portal.html`: replaced raster `wordmark-dose.webp` image on the login screen with razor-sharp vector text (`.login-wordmark-vec`, `Plus Jakarta Sans` bold geometric sans matching the uploaded brand typography) filled with an exact 18-stop pixel-sampled RGB gradient from the user's reference (`#010101 → #020922 → #032260 → #0360a3 → #05caeb → #035fb0 → #042baa → #131b4d → #341c34 → #762b1f → #c04611 → #da6929 → #cc4e04 → #220d02 → #030302`), with the **pitch-black left start widened (`0% → 15%`)** for seamless balance.

### Why
- Raster extraction of JPEG letters looked rough at display size; recreating the wordmark as true vector text with mathematically sampled gradient stops delivers infinite sharpness and smooth color transitions.

## [2026-12-30] — Removed GitHub Pages gradient eyebrow labels & added gray divider bar under section headings

### Changed
- `docs/index.html`:
  - Removed all 6 gradient `.eyebrow` subheadings above section `<h2>` titles and removed the unused `.eyebrow` CSS rule.
  - Added a subtle gray horizontal accent bar (`section h2::after`, `56px × 2px`, muted slate-gray for dark and light modes) between each section heading and its subtext.

### Why
- User asked to remove the gradient subheadings above main headings and replace that visual cue with a grayish bar under each main heading before the subtext.

## [2026-12-30] — Fixed GitHub Pages Sign In button contrast & styling in dark and light modes

### Changed
- `docs/index.html`:
  - Fixed CSS specificity clash where `.nav-links a.btn-dark` forced white text (`#fff`) onto the dark-mode white `.btn-dark` background, making the navbar **Sign In** button unreadable.
  - Restyled `.btn-dark` for **dark mode** (obsidian-graphite gradient with crisp `#f4f7fb` text, subtle cyan rim border, and cyan/orange hover glow) and **light mode** (deep slate-teal-to-charcoal gradient with crisp white text and subtle cyan/orange hover sweep).

### Why
- User reported the Sign In button looked bad in both dark and light modes.

## [2026-12-30] — Toned down GitHub Pages cyan/orange gradients with steeper dark falloff

### Changed
- `docs/index.html`:
  - Shifted dark-mode canvas closer to pure black (`--bg: #000000`, `.pages-bg` `#000000 → #020306 → #04060a`, darker glass cards).
  - Shrunk and softened animated background orbs (`48vmax`/`44vmax`/`34vmax`, lower peak alpha) while keeping the bright cyan (`0, 168, 243`) and orange (`255, 122, 47`) core hues and making the radial falloff steeper into dark shadow/transparent (ending by `46%–50%` instead of `70%–72%`). Light-mode orbs similarly reduced.
  - Kept bright cyan/orange accents (`--cyan: #00a8f3`, `--orange: #ff7a2f`) and switched `--grad`, `.hero-wordmark .w-dose`, 10-byte map blocks (`.b-mass`, `.b-seq`), and compression bar fills to steeper dark-to-black gradients; toned down dark-mode `.tag-done`/`.tag-plan` badge tints.

### Why
- User requested reducing the amount and intensity of blue/cyan and orange on the GitHub Pages site, keeping the brightest cyan and orange accents while dropping brightness more steeply into darker gradients with more black.

## [2026-12-30] — Extracted AeroDose gradient wordmark, pitch-black dark canvas & 3D particle-edge gray cards

### Added
- `docs/brand/media/wordmark-dose.webp` & `wordmark-dose-light.webp`: extracted **only the `AeroDose` wordmark text** (no A-logo) from user-uploaded brand artwork, keeping the exact `Dose` gradient intact (`black → blue → dark blue → orange → smoked black`) and rendering `Aero` crisp pure white for dark login backgrounds.

### Changed
- `server/static/aerodose-theme.css`:
  - Set dark-mode background to **pure pitch black (`#000000`)** across `body`, `.app-shell`, and `.main-area` so every panel (Consumption Trend, Stock Share by Cylinder, Fleet Status, KPIs, Insights, User Cards) stands out cleanly.
  - Upgraded dark-mode cards to **elevated grayish gradients** (`#202228 → #14161a`) with **3D beveled light-gray borders** (bright top specular edge, grounded darker bottom lip, layered inset & drop shadows) and a subtle **dispersing micro-particle dust sheen below every border edge** (`::after`).
- `server/static/portal.html`: replaced text `<h1>AeroDose</h1>` on the login artwork side with `/brand/media/wordmark-dose.webp` and bumped `?v=6` cache-busting query string across `portal.html`, `dashboard.html`, and `registry.html`.

### Why
- User requested using their exact supplied wordmark font/gradient (text only, no A-logo) on the login page, switching the dark dashboard background to pure pitch black so every box stands out clearly with grayish fills, and giving dark cards light-gray 3D beveled borders with dispersing particle dust below each edge.

## [2026-12-30] — Sharper login gradient & visible Dose spectrum, stripped filler subtitles, reordered sidebar

### Changed
- `server/static/portal.html`:
  - Tightened `.login-art-side::before` fade to sit cleanly **~25% from the login box / ~75% before `AeroDose`** so `Dose` is completely unobstructed.
  - Updated `Dose` text gradient to **pitch black → blue → dark blue → orange** (`#020305 → #0096e0 → #0a4270 → #de6620`) with a delicate rim & soft blue glow for crisp legibility against dark backgrounds.
  - Removed redundant topbar subtitles (`pageSub`), duplicate hero banners (`Welcome back...` / `Track remaining LPG...`, `Manage Linked AeroDoses / Swap cylinder labels...`), and filler panel subtitles; kept only meaningful data lines (verified tare count, cylinder label).
  - Moved `paused / offline or stale` breakdown into the **`Active AeroChips` KPI hover tooltip**.
- `server/static/dashboard.html`: removed topbar subtitle (`pageSub`) and placed **`Virtual Kitchen →`** at the bottom of `Tools` below `Profile & Themes`, `Download ML CSV`, and `Standalone Registry`.

### Why
- User noted the login fade obscured `Dose`, wanted `Dose` to sweep from pitch black through blue/dark blue into orange, wanted filler subtitles and duplicate hero banners stripped (moving secondary status breakdowns to hover tooltips), and wanted `Profile` positioned above `Virtual Kitchen`.

## [2026-12-30] — GitHub Pages fixed brooding orb background, transparent hero lockup & frosted glass scrolling

### Changed
- `docs/index.html`:
  - Implemented a **fixed, non-scrolling animated orb gradient background** (`position: fixed; inset: 0; z-index: -1; transform: translate3d(...)`, `prefers-reduced-motion` safe) using 5–6 shades darker brooding AeroDose tones (`#020305`, deep cyan `rgba(3,52,77,0.68)`, smoked ember `rgba(84,33,10,0.56)`), so text and sections scroll smoothly overhead while the background stays locked.
  - Defaulted GitHub Pages to Dark mode (Light/Dark toggle persisted via `localStorage` `ad_pages_mode`).
  - Replaced the white-background JPEG lockup (`aerodose-lockup.jpg`) with the transparent RGBA `aerodose-icon.png` + live HTML `AeroDose` wordmark (matching dark black-to-muted gradient on `Dose`).
  - Upgraded cards, pipeline steps, roadmap phases, and navbar to Apple frosted glass (`backdrop-filter: blur(14px) saturate(140%)`, dual specular border, layered shadow) with transparent scrolling sections.
  - Removed the colored top accent bar, `"Prototype Under Active Development"` pill, and verbose footer tagline while preserving technical sections such as the 10-byte storage engine.

### Why
- User requested a static non-scrolling dark brooding animated orb background with frosted glass scrolling content, elimination of the white JPEG hero box, and cleanup of unnecessary filler badges/taglines on GitHub Pages.

## [2026-12-30] — Fixed sidebar collapse gap, removed login flame, dark Dose gradient & Apple frosted glass cards

### Changed
- `server/static/aerodose-theme.css`:
  - Replaced CSS grid sidebar collapse with a **fixed emerging drawer** (`position: fixed; transform: translateX(-100%)` when collapsed) + matching weaker left-to-right gradient and deep elevation shadow; `.main-area` smoothly adjusts `padding-left: 252px → 0` and `.content` centers (`margin: 0 auto; max-width: 1380px`) with zero empty gap when closed.
  - Replaced mismatched per-card/blue/orange backgrounds with a **single unified left-to-right gradient** (`--dash-bg`: obsidian → deep slate → muted dark teal/ember).
  - Converted `.hero-banner` to melt directly into the unified page gradient (zero rectangle/image seam).
  - Styled `.panel`, `.kpi`, `.insight-card`, and `.user-card` as **Apple frosted glass** (`border-radius: 16px`, translucent `--card-bg`, `backdrop-filter: blur(14px) saturate(140%)`, dual specular border with brighter top edge, soft drop shadow).
  - Removed all colored dots on KPIs and all blue/yellow/orange left trim stripes on Insight cards.
- `server/static/portal.html`:
  - **Removed `cutout-flame.webp` floating flame** and its CSS animation completely from the login screen.
  - Enlarged `AeroDose` wordmark (`clamp(56px, 5.4vw, 78px)`) and changed `Dose` gradient to **begin from dark black** (`#06070a → #161d28 → #0e3a52 → #10556e → #6a3216`).
  - Redesigned KPI cards with quiet labels, subtle monochrome micro-icons, prominent `tabular-nums` figures, and hairline dividers.
  - Updated `.app-shell.show` to `display: block` so the fixed emerging drawer never causes a left-shift gap.
- `server/static/dashboard.html` & `registry.html`: aligned `.app-shell`, Apple frosted glass cards, and `?v=5` cache-busted theme URLs.

### Why
- User reported dead empty space when collapsing the sidebar, persistent flame glitch on login images, clashing hero/orange-under-Home backgrounds, AI-looking KPI boxes/dots/colored trims, and requested a darker black-origin `Dose` gradient plus Apple-style frosted glass cards emerging from a unified left-to-right gradient.

## [2026-12-30] — Login AeroDose gradient wordmark, owner-only Font Themes, richer dark portal gradients & GitHub Pages dark toggle

### Added
- `server/registry.py` & `server/server.py`: `app_settings` table + `GET/POST /api/v1/settings/font-theme` (site-wide font pairing readable by all pages, writable **strictly by `role="owner"`** via `require_owner()`).
- `server/static/aerodose-theme.css` & `aerodose-theme.js`: **5 researched font pairings** (`Editorial Classic` *Libre Baskerville + Helvetica Neue*, `Digital Newsroom` *Newsreader + Inter*, `Design Studio` *Instrument Serif + Instrument Sans*, `Warm Atelier` *Fraunces + DM Sans*, `Modern Classic` *Playfair Display + Source Sans 3*) loaded lazily on demand, with live preview swatch cards rendered exclusively in Owner **Profile & Themes**.

### Changed
- `server/static/portal.html`: login hero now renders **`Aero`** (white) + **`Dose`** (darker left-to-right AeroDose gradient `#006da8 → #0d8294 → #c95214`), grey divider bar beneath `AeroDose`, larger (`19px`) shaded subtitle underneath, and deeper left-to-right dark gradient blend across the image seam.
- `server/static/aerodose-theme.css`: deepened & enriched dark-mode `--dash-bg` across Customer & Owner portals with layered ocean-cyan & burnt-amber radial gradients fading down into `#020306` obsidian.
- `server/static/dashboard.html`: added **Typography / Font Themes (Owner Only)** swatch panel inside **Profile & Themes**.
- `docs/index.html`: added Sun/Moon **Light / Dark mode toggle** button to the GitHub Pages navbar persisted in `localStorage` (`ad_pages_mode`).

### Why
- User requested the refined `Aero`/`Dose` login wordmark with grey bar below and larger shaded subtitle, owner-only researched font theme pairings, Light/Dark toggle on GitHub Pages, and richer dark color gradients throughout the Customer Portal.

## [2026-12-30] — Full performance pass: WebP (-82%), gzip (-76%), HTTP caching/ETag, non-blocking fonts & API TTL cache

### Added
- `docs/brand/media/*.webp` & `docs/brand/aerodose-icon.webp`: converted all banners and transparent cutouts to WebP using C-backed `libwebp`/Pillow (`1,839 KB → 330 KB`, **-82%** total media weight; e.g., `cutout-cylinders` `823 KB → 105 KB`, `cutout-flame` `141 KB → 30 KB`, `banner-login` `57 KB → 14 KB`).

### Changed
- `server/server.py`: added stdlib `gzip` compression (`/` `91.8 KB → 22.4 KB`, **-76%**; `/kitchen` `22.4 KB → 6.8 KB`, **-70%**; CSS `5.0 KB`, JS `2.6 KB`), 7-day `immutable` `Cache-Control` + conditional `ETag`/`304` for `/brand/` and `/static/`, and a `1.5 s` TTL in-memory cache for `GET /api/v1/dashboard` (invalidated immediately on writes).
- `server/static/aerodose-theme.css` & `aerodose-theme.js`: switched all banner/login references to `.webp`, removed `background-attachment: fixed` and topbar `backdrop-filter: blur(12px)` repaint traps, and added idle-time preloading (`requestIdleCallback`) for the next rotating login background so transitions never stall.
- `server/static/portal.html`, `dashboard.html`, `registry.html`, `kitchen.html`: switched Google Fonts to non-render-blocking (`media="print" onload="this.media='all'"` + `<noscript>`), deferred `aerodose-theme.js?v=3`, added `decoding="async"` + icon preloads, replaced heavy `filter: blur(60px)` animated login orbs with zero-blur radial gradients, and added `document.visibilityState` smart polling so background tabs stop hammering Flask/SQLite.

### Why
- User reported slow page loads and possible stalled transition images; audit revealed uncompressed responses (`no-cache`, zero gzip), oversized PNG cutouts, render-blocking external fonts, and GPU repaint traps. Verified CSS brace balance and zero broken asset URLs across all pages.

## [2026-12-30] — Minimal login hero, editorial card geometry, gradual dark dashboard fade & fixed typography

### Changed
- `server/static/portal.html`: simplified the login artwork overlay to **only `AeroDose`** as the display heading and **`Know what’s left in every cylinder, before service slows down.`** as its subtitle; removed the extra description paragraph, eyebrow, and prototype footer line; removed the rainbow stripe atop `.login-panel`.
- `server/static/aerodose-theme.css`, `portal.html`, `dashboard.html`, `registry.html`, `kitchen.html`:
  - Removed all colored top accent bars (`.accent-line` / `.accent-bar`).
  - Added a gradual atmospheric vertical gradient (`--dash-bg`) across logged-in dashboards fading smoothly into deep obsidian in dark mode, with translucent blurred topbars and seamless borderless `.hero-banner` fades.
  - Replaced generic rounded boxes & loud `border-top` stripes with tailored **3px architectural corners**, layered ambient drop shadows, subtle inner top highlights, and restrained glowing indicator dots on KPIs.
  - Replaced overused `Courier Prime` (typewriter) on UI chrome, labels, table headers, badges, dropdowns, and tooltips with `Helvetica Neue` / `Arial`, reserving `Courier Prime` strictly for stamped editorial labels (e.g., `Local Demo Code`).

### Why
- User requested minimal `AeroDose` login hero copy, removal of the colored top bars, proper font usage, a very dark gradual gradient fade behind logged-in dashboards, and non-AI-looking card shapes/shadows.

## [2026-12-30] — Added collapsible sidebar & seamless login border gradient merge

### Changed
- `server/static/aerodose-theme.css` & `server/static/aerodose-theme.js`: added shared `.sb-toggle` button and `.app-shell.sb-collapsed` transition persisted in `localStorage` (`ad_sb_collapsed`), dispatching a `resize` event after collapse/expand so Canvas charts redraw at full width.
- `server/static/portal.html` & `server/static/dashboard.html`: placed the sidebar hide/show icon button in the topbar next to the page title.
- `server/static/portal.html`: added a wide horizontal `::before` gradient mask on `.login-art-side` dissolving the rotating background photo seamlessly into `var(--canvas)` in both Light and Dark modes, plus a subtle frosted backdrop on `.login-panel`.

### Why
- User requested making the sidebar hideable and fading/merging the seam between the login image and the login prompt smoothly via gradient.

## [2026-12-30] — Locked login to AeroDose theme, icon mode toggle, Profile theme swatches & rotating login photos

### Added
- `docs/brand/media/banner-login-2.jpg`, `banner-login-3.jpg`, `banner-login-4.jpg`, `banner-login-5.jpg`: four additional portrait login backgrounds graded with AeroDose cyan/orange washes so every login visit rotates to a different photo (multi-burner stove, blue+orange burner tip, macro blue burner ring, moody LPG cylinder rack).
- `server/static/aerodose-theme.js` & `server/static/aerodose-theme.css`: added `lockSignature()`, `renderThemeSwatches()` visual palette cards, `nextLoginBanner()` rotating image cycler, and compact Sun/Moon SVG icon button for `[data-ad-mode-toggle]`.

### Changed
- `server/static/portal.html`: removed theme dropdown from login and topbar; locked login screen to `AeroDose Signature` (restoring the user's saved theme upon sign-in); left only the Sun/Moon icon button on login; added **Appearance & Themes** swatch cards inside **Profile**; rotated the right-hand login photo on every load and logout.
- `server/static/dashboard.html`: moved theme selection out of the topbar into a new **Profile & Themes** tab with visual swatch cards and icon-only Light/Dark button.
- `server/static/registry.html`: switched topbar toggle to the compact Sun/Moon icon button and removed the redundant dropdown.

### Why
- User requested removing the theme picker from login, keeping login locked to the AeroDose brand theme with only a clean icon-based Light/Dark button, placing theme selection inside Profile, and rotating distinct background images on each login.

## [2026-12-30] — Deepened Dark Mode surfaces across all 5 palettes

### Changed
- `server/static/aerodose-theme.css`: darkened `--rail`, `--canvas`, `--surface`, `--surface-alt`, `--border`, `--border-strong`, `--chart-grid`, and `--track-bg` across all 5 dark themes (`AeroDose Signature` `#06080c`/`#0c1016`, `Nord` `#12161d`/`#1a2029`, `Tokyo Night` `#0c0e15`/`#131622`, `Gruvbox` `#121110`/`#1b1918`, `Catppuccin` `#0b0b12`/`#12121e`) while preserving accent hues and readable text contrast.

### Why
- User requested a deeper, darker dark mode across both Owner and Customer portals.

## [2026-12-30] — Remade Owner Console, 5×2 Theme System, Forgot-Password Flow & Blended Flame/Cylinder Media

### Added
- `docs/brand/media/` processed photographic assets created from user-supplied references:
  - `banner-login.jpg` (cyan/orange swirl merged with blue burner ring and wispy flame)
  - `banner-hero-dark.jpg` (multi-burner dark stove + blue ring + AeroDose glow)
  - `banner-hero-light.jpg` (airy light wash with soft flame & burner fade)
  - `banner-cylinders-dark.jpg` (isolated yellow LPG cylinder rack fading seamlessly into slate/cyan/orange gradient)
  - `cutout-cylinders.png`, `cutout-burner.png`, `cutout-flame.png` (transparent gradient-masked cutouts)
- `server/static/aerodose-theme.css` & `server/static/aerodose-theme.js`: shared design tokens for **5 curated palettes** (`AeroDose Signature`, `Nord`, `Tokyo Night`, `Gruvbox`, `Catppuccin`) × **Light & Dark modes**, synced via `localStorage` across Owner Console, Registry, and Customer Portal, plus global editorial `Courier Prime` hover tooltips (`#floatTip`).
- `server/registry.py` & `server/server.py`:
  - `password_reset_tokens` table + `create_password_reset()` / `reset_password_with_code()` (6-digit code, 15-min expiry, scrypt-hashed, single-use) and `POST /api/v1/portal/forgot-password` + `POST /api/v1/portal/reset-password` (returns clearly labeled `demo_code` in local prototype mode since no SMTP server is attached).
  - Enhanced `GET /api/v1/dashboard` with bidirectional `users` linkage array (per-user linked chips, aggregate LPG, burn rate, online/paused/offline counts, packet counts, soonest empty), `unassigned_chips`, `clock_health`, and plain-English `insights` (zero gas-leak detection claims).

### Changed
- `server/static/dashboard.html`: completely remade to match the polished sidebar design with 4 tabs (`Overview`, `Users & Links`, `Telemetry & Storage`, `Registry & QR`), gradient banners, per-user cards + instant owner reassignment lookup table, light/dark + theme selector, editorial tooltips on every control/column, and fleet insights.
- `server/static/registry.html`: restyled to share the exact same theme system, cylinder banner, and editorial typography.
- `server/static/portal.html`: upgraded login screen to a split animated layout with drifting CSS gradient orbs + breathing flame cutout + password show/hide toggle + animated 3-step Forgot Password flow (6-digit OTP boxes + SVG checkmark success); added 5×2 theme switcher, hero/cylinder banners, and Customer Home Insights strip.
- `server/static/kitchen.html` & `docs/index.html`: removed small grey bullet-separated (`•`) subheadings across the entire site.

### Why
- Fulfilled user request to confirm & expose bidirectional AeroUser ↔ AeroDose linkage, remake Owner dashboards with Light/Dark modes and multiple curated themes, add an animated Forgot Password flow, blend uploaded burner/flame/cylinder imagery seamlessly into banners and cutouts, add editorial-font tooltips everywhere, and eliminate AI-esque bullet-separated grey subtitles.

## [2026-12-30] — Switched all web pages to editorial typography & themed link shades

### Changed
- Updated `docs/index.html`, `server/static/portal.html`, `server/static/kitchen.html`, `server/static/dashboard.html`, and `server/static/registry.html`:
  - **Headings / Titles:** `Libre Baskerville` (fallback: `Times New Roman`, `Times`, `Georgia`, serif).
  - **Body / UI:** `Helvetica Neue`, `Helvetica`, `Arial`, sans-serif.
  - **Technical Labels / Badges / Eyebrows / Table Headers:** `Courier Prime` (typewriter, fallback `Courier New`).
  - **Code / Commands / Formulas / Tabular Readouts:** `JetBrains Mono`.
  - **Links:** distinct shades for default, visited, and hover states (deep teal-blue `#00689d` → slate `#47627d` → warm orange `#d95d18` on light pages; cyan `#38bdf8` → `#93c5fd` → `#fb923c` on dark pages).

### Why
- User requested replacing generic AI fonts with chic, bold editorial typography (`Libre Baskerville` / `Times New Roman` + `Helvetica` + typewriter + `JetBrains Mono` for code) and clearly differentiated link colors across the website.

## [2026-12-30] — Assigned Virtual Kitchen simulator stations to dedicated `VK` customer

### Changed
- `server/server.py` (`/api/v1/kitchen/setup`): assigns `tandoor-01`, `fryer-02`, and `reserve-03` to `vk@aerodose.local` (`VK` Virtual Kitchen customer) so `CU` stays isolated on `meow00`.

### Why
- Lets you demo a 3-station restaurant customer (`VK`) separately from the single-chip Wokwi customer (`CU`) and the Owner Console (`AK`).

## [2026-12-30] — Added interactive Virtual Kitchen Simulator website (`/kitchen`)

### Added
- `server/static/kitchen.html`: live browser-based simulator with `1× / 10× / 60× / 300×` IST simulation speed, per-station burner flame sliders (`tandoor-01`, `fryer-02`, `reserve-03`), vibration noise toggles, cylinder swap buttons, simulated Wi-Fi outage + batch replay, and 1-click demo presets (`Lunch Rush`, `Afternoon Lull`, **`Inject Regime Shift`** to demonstrate adaptive OLS window trimming live!).
- `server/server.py`: added `GET /kitchen` and `POST /api/v1/kitchen/setup` to register/sync virtual station labels and verified tare weights.
- `server/static/dashboard.html`: added `Virtual Kitchen →` button in the Owner Console header.

### Why
- Gives judges and teammates an interactive way to fast-forward time, trigger regime shifts, cylinder swaps, and outages directly in the browser without waiting hours in Wokwi.

## [2026-12-30] — Added non-destructive two-sided clock verification (observe drift, don't force clock jumps)

### Changed
- `firmware/aerochip/src/time_sync.cpp` & `src/main.cpp`: automatically checks NTP sync right before every reading (retries every 60 s while unsynced, hourly once synced).
- `firmware/aerochip/src/transport_wifi.cpp`: checks `server_unix_ts` in every reply and logs a warning if drift exceeds `±30 s`, without forcibly overwriting the ESP32 clock.
- `server/registry.py` & `server/server.py`: added `clock_drift_s` (`received - measured`) and `clock_status` (`ok` / `delayed_replay` / `drift_warn` / `unsynced`) to SQLite (auto-migrated) and CSV (auto-migrated).

### Why
- Provides two-sided time verification between AeroChip and server while avoiding clock-jump bugs (negative `dt`, latency bias, overwriting timestamps on offline replays).

## [2026-12-30] — Redesigned Customer Web App (`/`) + Adaptive Probabilistic Forecast + 7-Day Undo + Profile

### Changed
- `server/static/portal.html`: complete redesign inspired by clean SaaS & charcoal-rail dashboards using the exact AeroDose logo palette (`#181c23` charcoal, `#00a8f3` cyan, `#ff7a2f` orange), **Plus Jakarta Sans** + **IBM Plex Mono** fonts, and custom floating hover tooltips (`data-tip`) across all controls/metrics/columns.
  - **Home:** total usable LPG, active chip count, combined burn rate, soonest P50 empty, smooth Bezier spline trend chart, cylinder stock-share donut, and horizontal fleet status bars.
  - **Analysis & Predictions:** per-AeroChip selector, detailed spline chart with swap/noise markers, **live Probabilistic Prediction** (P10/P50/P90 + `R²` + adaptive timeframe explanation + candidate window comparison table), **ML-Assisted Prediction frontend framework** (horizon/model selectors, planned features, honest `Coming Soon` badge), and recent readings table.
  - **Manage AeroDoses:** pair via ID+Key or QR link, **multi-warning Remove modal** (requires typing chip ID), and **7-day Undo shelf** with countdown & 1-click restore.
  - **Profile:** initials avatar, account summary, timezone preference, and **Change Password** form.
  - **Split-panel Login:** charcoal brand panel + clean login form (`User Initials` / `AeroChip Key` / QR paste).
- `server/server.py`: upgraded `compute_probabilistic_prediction()` to **OLS regression + `R²` + `SE_slope` + split-half regime-homogeneity detection** across `15m / 30m / 1h / 2h / 4h / 6h / Full segment` windows, returning P10/P50/P90 bounds and full window diagnostics. Added `/api/v1/portal/chips/add`, `/remove`, `/undo-remove`, and `/change-password`.
- `server/registry.py`: added soft-remove columns (`removed_at`, `undo_until`, `previous_owner_email`), `list_removed_chips_for_owner()`, `soft_remove_chip_from_owner()`, `undo_remove_chip()`, and `change_user_password()`.

### Why
- Delivers a polished, non-generic, logo-faithful customer web app with real adaptive consumption forecasting (avoiding both idle-baseline dilution and narrow-window noise spikes), safe reversible device management, and an honest ML-assisted prediction framework ready for the backend model later.

## [2026-12-30] — Added Python Virtual Restaurant Simulator (`simulator/virtual_restaurant.py`)

### Added
- `simulator/virtual_restaurant.py`: stdlib-only multi-station simulator (`tandoor-01`, `fryer-02`, `reserve-03`) with IST meal-period demand curves, `--backfill-hours` historical seeding, local SQLite friendly-name & tare-weight syncing (`--no-seed-db` to disable), cylinder swap events (`STEP_CHANGE`), `is_simulated: true` tagging, and two-way `logging_enabled` respect via `GET /api/v1/ping` when paused.

### Why
- Populates the Owner Dashboard with a realistic multi-station commercial kitchen alongside live Wokwi `meow00` for colleague/panel demos and ML dataset generation.

## [2026-12-30] — Added Portal Login launcher to GitHub Pages site

### Changed
- `docs/index.html`: added **Sign In** navbar button, hero **Sign In to Portal** CTA, and `#login` section with local/ngrok URL presets (`localStorage`-saved) launching the running AeroDose login portal.

### Why
- Lets anyone visiting `https://archi-exe.github.io/AeroDose/` jump straight into the live Owner/Customer login portal when `server.py` (local or ngrok/cloud) is running.

## [2026-12-30] — Synced firmware, server & dashboards to IST (+05:30) + added timezone selector

### Changed
- `firmware/aerochip/`: updated `transport_wifi.cpp`, `main.cpp`, `storage_pack.cpp`, and `config.h` so `measured_at`, Serial status, and hex-dump decode display IST (`+05:30`) while keeping `unix_ts` as standard epoch.
- `server/registry.py` & `server/server.py`: switched `utc_now_iso()`, `received_at_utc`, and ML calendar features (`day_of_week`, `hour_float`) to IST (`+05:30`).
- `server/static/dashboard.html` & `server/static/portal.html`: added a `TZ` dropdown (`IST +05:30` default, `UTC`, `Browser Local`) persisted in `localStorage`.

### Why
- User requested IST clocks across Wokwi, server, and dashboards, plus an easy option to switch timezones.

## [2026-12-30] — Include `measured_at` in dedup key so Wokwi restarts aren't skipped as duplicates

### Changed
- `server/server.py` (`make_dedup_key`) & `server/registry.py` (`load_all_dedup_keys`): changed deduplication key from `(aerochip_id, boot_count, seq, "")` to `(aerochip_id, boot_count, seq, measured_at)`.

### Why
- Wokwi resets emulated flash on every fresh simulator start, resetting `boot_count` to `1` and `seq` to `1`.
- Without `measured_at` in the dedup key, restarting Wokwi caused new readings (`boot=1, seq=1..10`) to be silently skipped (`duplicates_skipped`) instead of updating the dashboard.
- True retries/replays still share the exact same `measured_at` and remain deduplicated.

## [2026-12-30] — Auto-migrate legacy CSV headers in `init_state()`

### Changed
- `server/server.py`: `init_state()` now checks `reader.fieldnames != CSV_COLUMNS` on startup and automatically migrates older `station_id`/`cylinder_id` CSVs to the current 22-column `aerochip_id`/`cylinder_name` schema.

### Why
- Live dashboard check caught that `data/aerodose_measurements.csv` still had the earlier `station_id` header, which would misalign columns on new writes.

## [2026-12-30] — Persisted server counters in SQLite & added two-way AeroChip sync

### Changed
- `server/registry.py`: added `server_stats` table (`inc_stat`, `get_persistent_stats`, `load_all_dedup_keys`, `load_recent_measurements`) so `rows_written`, `replayed_count`, `duplicates_skipped`, `paused_skipped`, `invalid_rejected`, dedup keys, and dashboard history survive server restarts.
- `server/server.py`: replaced `init_csv()` with `init_state()` backed by SQLite, included two-way state (`logging_enabled`, `cylinder_name`, `server_unix_ts`) in every `POST` response, and added `GET /api/v1/ping` for paused AeroChip heartbeats.
- `firmware/aerochip/`:
  - `transport_wifi.h/.cpp`: parses server JSON replies (`logging_enabled`, `cylinder_name`) and adds `wifiPingServer()`.
  - `device_identity.h/.cpp`: syncs `cylinder_name` changes to NVS and tracks `logging_enabled`.
  - `config.h` & `main.cpp`: increased `MAX_FLUSH_BATCHES_PER_TICK` to `10` (200 records/tick) for fast recovery after server outages, and pauses sensor logging when `logging_enabled == false` while polling `/api/v1/ping`.

### Why
- Fixes server counters (`duplicates_skipped`, `paused_skipped`, etc.) resetting to 0 after server restarts.
- Establishes true two-way communication: AeroChip buffers 10-byte records locally whenever the server goes down, batch-flushes them when the server returns, and receives live `Stop/Start Logging` and `cylinder_name` updates back from the server.

## [2026-12-30] — Unified `/` as single role-based login portal (Owner vs Customer)

### Changed
- `server/registry.py`: added `role` (`owner` | `customer`) to `users` table (with auto-migration) and `set_user_role()`.
- `server/server.py`:
  - `GET /` now serves the login portal when logged out, the **Owner/Maker Console** when logged in with an `owner` account, or the **Customer Dashboard** when logged in with a `customer` account or AeroChip/QR credentials.
  - Protected `/registry`, `/api/v1/dashboard`, `/api/v1/csv`, `/api/v1/aerochips*`, and `/api/v1/users*` behind `require_owner()`.
  - `/portal` redirects cleanly to `/`.
- `server/static/portal.html`, `dashboard.html`, `registry.html`: added role-based redirect on owner login and **Log Out** buttons across all views.

### Why
- Provides one clean entry point (`http://127.0.0.1:5000/`) that routes owners to full telemetry/registry tools and customers to their simplified cylinder view based on backend-validated credentials.

## [2026-12-30] — Added customer User Portal (`/portal`) with initials/QR login & Maker/User separation

### Added
- `server/static/portal.html`: light, customer-facing AeroDose web portal at `/portal`:
  - **Login gate** validated by backend (`POST /api/v1/portal/login`, signed `HttpOnly` cookie session) supporting **User Initials / Email + Password** or **AeroChip ID + Key**, plus a bottom QR notice supporting phone QR scanner links (`?id=...&key=...` or `aerodose://pair?...`).
  - **Customer dashboard:** shows remaining LPG gauge (or gross weight honestly if tare isn't set), active/paused/stale/offline status, honest burn-rate & depletion range, 1-click **Stop/Start Logging**, **I Replaced Cylinder** swap modal, and clean usage chart.
- `server/server.py`: added `/portal`, `/api/v1/portal/login`, `/api/v1/portal/logout`, `/api/v1/portal/data`, `/api/v1/portal/chips/<id>/toggle-logging`, `/api/v1/portal/chips/<id>/swap-cylinder`, and `compute_burn_rate_and_eta()`.
- `server/registry.py`: added `initials` column to `users` (with auto-migration), `verify_user_login()` matching email/initials/name, `list_chips_for_owner()`, and `get_recent_measurements()`.
- `server/static/dashboard.html`: added `User Portal →` link in the Maker/Owner dashboard header.

### Why
- Separates the **Owner/Maker Console** (`/` and `/registry`) from the **Customer/User Website** (`/portal`), where users log in via initials or QR code and see only their own cylinders in plain language.

## [2026-12-30] — Simplified identity to readable 3-table model, QR/key login & auto-logging toggle

### Changed
- `server/registry.py`: replaced 7-table eFuse/hash schema with 3 easy-to-read tables (`users`, `aerochips`, `measurements`).
  - Removed eFuse MAC binding and separate `claim_code` vs `device_token` split — `aerochip_id` + `chip_key` now work directly on both the chip and its QR pairing link (`aerodose://pair?id=meow00&key=...`).
  - Added auto-registration & auto-logging (`ensure_chip_online()` sets `logging_enabled = 1` automatically when any AeroChip comes online).
  - User passwords remain salted `scrypt` hashed.
- `server/server.py`: simplified API to `/api/v1/aerochips` (`GET`/`POST`/`PATCH`/`DELETE`/`toggle-logging`), `/api/v1/login`, and `/api/v1/users`; returns `200 {"status": "paused"}` when the user pauses logging so the chip does not needlessly fill its flash queue.
- `server/static/registry.html`: clean table showing `aerochip_id`, friendly name, cylinder name, tare weight, owner email, login key, copyable QR pairing link, **Stop/Start Logging**, **Edit** modal, **Del**, QR/credentials **Test Login**, and **Users**.
- `server/static/dashboard.html`: displays friendly `chip_name`, `aerochip_id`, `cylinder_name`, `PAUSED` badge, and 1-click **Stop Logging / Start Logging** button per AeroChip.
- `firmware/aerochip/`: removed `ESP.getEfuseMac()` from `device_identity.h/.cpp`; renamed config fields to `AEROCHIP_ID`, `CHIP_NAME`, `CYLINDER_NAME`, `AEROCHIP_KEY` (`0.4.0-simple`); updated `transport_wifi.cpp` (`X-AeroChip-Key`) and `main.cpp`.

### Why
- User preferred a simpler, readable, editable identity model for early demos without eFuse MAC locking yet, with automatic logging whenever an AeroChip comes online until stopped by the user or power loss.

## [2026-12-30] — Implemented AeroChip Identity, Registry DB, Token Auth & QR Claim Flow

### Added
- `server/registry.py`: zero-dependency SQLite store (`data/aerodose.db`, WAL mode, mirrors dossier PostgreSQL schema: `organisations`, `users`, `restaurants`, `devices`, `cylinders`, `station_assignments`, `measurements`).
  - Supports simple IDs like `meow00` and future structured IDs (`^[A-Za-z0-9][A-Za-z0-9_-]{2,47}$`).
  - Stores device tokens & QR claim codes strictly as **SHA-256 hashes**; user passwords as salted **scrypt** hashes.
  - Binds physical ESP32 factory eFuse MAC (`chip_uid`) on first verified check-in and flags `uid_mismatch` if cloned.
  - Generates compact QR sticker URIs: `aerodose://claim?d=<device_id>&m=<model>&c=<claim_code>`.
- `server/static/registry.html`: branded UI at `/registry` to register users, register new AeroChips (one-time credential + QR URI reveal), claim chips, and revoke compromised chips.
- `firmware/aerochip/include/device_identity.h` & `src/device_identity.cpp`: reads factory `ESP.getEfuseMac()`, persists `device_id` (`meow00`), `model`, `token`, and `claim_code` in NVS, and prints identity + QR URI (`i` serial command).
- `firmware/aerochip/include/secrets.example.h`: template for gitignored `secrets.h`.

### Changed
- `.gitignore`: added `data/*.db`, `data/*.db-wal`, `data/*.db-shm`, and `firmware/aerochip/include/secrets.h` so local databases and device tokens never leak to GitHub.
- `server/server.py`: integrated `Registry` with `X-Device-Token` verification (`verified` / `uid_mismatch` / `unverified` / `revoked` → `403`, optional `AERODOSE_STRICT_AUTH=1` → `401`), SQLite measurement storage, active cylinder assignment tare lookup, and `/registry` + `/api/v1/devices/*` + `/api/v1/users/*` endpoints.
- `server/static/dashboard.html`: added `Devices & Registry` link and `VERIFIED` / `UNVERIFIED` / `UID MISMATCH` auth badges on station cards.
- `firmware/aerochip/include/config.h`, `src/transport_wifi.cpp`, `src/main.cpp`: switched default test ID to `meow00` (`AD-C1-DEV`, `0.3.0-id`), added `X-Device-Token` header on both HTTP and HTTPS requests, sent `chip_uid`/`model`/`hw_revision` in payload (keeping the 10-byte flash record unchanged!), and added `i` Serial command.

### Why
- Gives every AeroChip a unique cryptographic and hardware-bound identity (`meow00` first, extensible to structured fleet IDs), separates QR ownership claiming from device telemetry authentication, and protects the public GitHub repository from ever receiving credentials or local databases.

## [2026-12-30] — Added AeroDose logo header & GitHub Pages link to `README.md`

### Changed
- `README.md`: added centered `docs/brand/aerodose-lockup.jpg` logo banner, concise tagline, and direct links to the live GitHub Pages site (`https://archi-exe.github.io/AeroDose/`), dossier, and changelog.

### Why
- Makes the GitHub repository landing page (`https://github.com/Archi-exe/AeroDose`) visually cohesive with the brand and immediately links evaluators to the live Pages site.

## [2026-12-30] — Cropped brand logos, transparent PNG icon, and branded live dashboard

### Changed
- Tightly cropped `docs/brand/aerodose-icon.jpg` (`600x513`) and `docs/brand/aerodose-lockup.jpg` (`1256x295`), removing excess whitespace and corner artifact.
- Generated transparent `256x256` `docs/brand/aerodose-icon.png` for crisp favicons and navbar/dashboard rendering.
- `docs/index.html`: switched favicon, navbar, and footer marks to `brand/aerodose-icon.png`.
- `server/server.py`: added `/brand/<filename>` route serving `docs/brand/` assets (`py_compile` verified).
- `server/static/dashboard.html`: added favicon, cyan-to-orange top accent stripe, and replaced placeholder `"AD"` badge with `aerodose-icon.png`.

### Why
- Unifies visual identity across both the public GitHub Pages site and the local live demo dashboard using the official AeroDose brand marks.

## [2026-12-30] — Excluded telemetry CSVs from Git and published to GitHub + Pages

### Changed
- `.gitignore`: added `data/*.csv` and `data/**/*.csv` so runtime measurement logs stay local and out of the public repository.
- Initialized Git repository on `main`, created public `Archi-exe/AeroDose` on GitHub, pushed initial commit, and enabled GitHub Pages (`main` → `/docs`).

### Why
- User requested keeping measurement CSV data out of the public repo while publishing the codebase and branded GitHub Pages site (`docs/`).

## [2026-12-30] — Added branded AeroDose GitHub Pages site (`docs/`)

### Added
- `docs/brand/aerodose-icon.jpg`, `docs/brand/aerodose-wordmark.jpg`, `docs/brand/aerodose-lockup.jpg` (copied from user-uploaded brand assets).
- `docs/index.html`: responsive GitHub Pages landing page using AeroDose's logo, lockup, favicon, and cyan-to-orange brand gradient.
  - Covers the core weighing concept (`L(t) = G(t) - T`), end-to-end architecture pipeline, 10-byte bit-packed byte map + compression comparison bars, honest prototype status & safety boundaries, and 4-stage roadmap.

### Why
- Putting the site in `docs/` lets GitHub Pages deploy directly from `main → /docs` with zero build tools or extra branches.
- Preserves honest dossier framing (simulated prototype, no unverified leak-detection or safety-certification claims) for judges, mentors, and teammates.

## [2026-12-30] — Added offline-ready AeroDose live monitoring dashboard

### Added
- `server/static/dashboard.html`: dark telemetry UI served locally at `http://127.0.0.1:5000/` with zero CDN/npm dependencies (works completely offline for live demos).
  - KPI cards: gross mass (with honest `Tare unverified` note), station health (`ONLINE`/`STALE`/`OFFLINE` + age/RSSI/boot), flash ring buffer depth (`X / 60,000` + dropped count), ingestion/dedup counters, and 10-byte compression summary.
  - Interactive HiDPI `<canvas>` chart with hover tooltip, clearly distinguishing `live` (cyan circle), `replayed` (amber diamond), and anomaly/`STEP_CHANGE` markers (red ring).
  - Clickable station list filter + storage footprint bar chart (`~310 B` JSON vs `32 B` CSV vs `10 B` PackedRecord).
  - Live telemetry packet feed table + one-click `Download ML CSV` button.
- `server/server.py`: added rolling in-memory buffer (`RECENT_ROWS`, `STATION_STATE`, loaded from CSV on startup), `replayed_count` stat, `GET /`, and `GET /api/v1/dashboard`.

### Why
- Gives the upcoming local colleague/panel demo strong visual clarity without relying on venue Wi-Fi or cloud cold starts.
- Makes the outage-buffer-replay cycle unmistakably visible (gap backfills with amber `replayed` diamonds, queue depth drops to `0`, and duplicate count proves idempotency).

## [2026-12-30] — Switch Wokwi VS Code target to `http://host.wokwi.internal:5000`

### Changed
- `firmware/aerochip/include/config.h`: changed `SERVER_BASE_URL` from `https://factsheet-suction-afar.ngrok-free.dev` to `http://host.wokwi.internal:5000`.
- Rebuilt `.pio/build/esp32dev/firmware.bin` and re-merged `.pio/build/esp32dev/firmware.merged.bin`.

### Why
- Confirmed from boot log: LittleFS mounted cleanly (`0 / 60000`, `depth=1/60000`) and Wokwi for VS Code assigned IP `10.13.37.2` (Private Gateway).
- `https://factsheet-suction-afar.ngrok-free.dev` returned `tls=-80` (`-0x0050`, `MBEDTLS_ERR_NET_CONNECT_FAILED`).
- `http://host.wokwi.internal:5000` connects directly to the local Flask `server.py` on the host machine — faster, zero TLS overhead, and works even without ngrok while simulating locally.

## [2026-12-30] — Pre-build merged LittleFS flash image for Wokwi + add TLS error logging

### Changed
- Added `firmware/aerochip/data/.gitkeep` so `pio run -t buildfs` builds a formatted empty `littlefs.bin`.
- Merged `bootloader.bin` (`0x1000`), `partitions.bin` (`0x8000`), `firmware.bin` (`0x10000`), and `littlefs.bin` (`0x290000`) into `.pio/build/esp32dev/firmware.merged.bin` via `esptool v5.4.0`.
- Updated `firmware/aerochip/wokwi.toml` to load `firmware.merged.bin`.
- Updated `firmware/aerochip/src/storage_queue.cpp` to pass explicit `LittleFS.begin(true, "/littlefs", 10, "spiffs")`.
- Updated `firmware/aerochip/src/transport_wifi.cpp` to log `secClient.lastError(...)` on HTTPS failures.

### Why
- Wokwi for VS Code showed `Queue: 0 / 0 records` (`Next Seq: 0`) because `firmware.bin` alone did not include a formatted LittleFS image at `0x290000`.
- Added `secClient.lastError(...)` logging to diagnose the exact reason Wokwi reported `connection refused` to ngrok (`https://factsheet-suction-afar.ngrok-free.dev`).

## [2026-12-30] — Converted firmware to PlatformIO + Wokwi for VS Code

### Changed
- Renamed/restructured `firmware/aerochip-wokwi/` → `firmware/aerochip/`:
  - Headers (`*.h`) → `firmware/aerochip/include/`
  - Sources (`*.cpp`, `sketch.ino` → `main.cpp`) → `firmware/aerochip/src/`
  - Removed `libraries.txt` (replaced by `lib_deps` in `platformio.ini`).
- Added `firmware/aerochip/platformio.ini` (`espressif32`, `esp32dev`, `arduino`, `partitions.csv`, `littlefs`, `bogde/HX711@^0.7.5`).
- Added `firmware/aerochip/wokwi.toml` pointing Wokwi for VS Code at `.pio/build/esp32dev/firmware.bin` and `firmware.elf`.
- Updated `.gitignore` to ignore `.pio/`, and updated `README.md` with VS Code + PlatformIO + Wokwi run steps.

### Why
- User installed VS Code + PlatformIO IDE + Wokwi Simulator locally, eliminating manual browser tab copy-pasting.
- Standard `include/` + `src/` layout gives full C++ IntelliSense, clean separation, and builds for both Wokwi simulation and real ESP32 USB flashing from the same folder.

## [2026-12-30] — Fix 15 ms `WiFiClientSecure::setTimeout` bug on Arduino-ESP32 3.x

### Changed
- `firmware/aerochip-wokwi/transport_wifi.cpp`: removed `secClient.setTimeout(HTTP_TIMEOUT_MS / 1000)` and added `http.errorToString(outCode)` logging on failures.

### Why
- Wokwi runs Arduino-ESP32 3.x (seen from `joltwallet__littlefs` in the boot log), where `NetworkClientSecure::setTimeout()` takes **milliseconds**, not seconds. Passing `15000 / 1000 = 15` set a 15 ms TLS socket timeout, causing `HTTP -1` before the TLS handshake could finish.
- Letting `http.setTimeout(HTTP_TIMEOUT_MS)` manage the timeout works consistently across both Arduino-ESP32 2.x and 3.x.

## [2026-12-30] — Fix Wokwi HTTPS `HTTP -1` timeout/client scoping

### Changed
- `firmware/aerochip-wokwi/config.h`: bumped `HTTP_TIMEOUT_MS` from `6000` to `15000`.
- `firmware/aerochip-wokwi/transport_wifi.cpp`: scope-isolated `WiFiClientSecure` vs `WiFiClient`, set `secClient.setTimeout(HTTP_TIMEOUT_MS / 1000)`, and disabled keep-alive (`http.setReuse(false)`).

### Why
- Verified `server.py` and `ngrok http 5000` (`https://factsheet-suction-afar.ngrok-free.dev`) were both running and healthy, yet Wokwi returned `HTTP -1` before reaching ngrok.
- Wokwi's virtual TLS handshake can exceed 6 s on first connect, and allocating both `WiFiClient` and `WiFiClientSecure` simultaneously on the stack wastes memory.

## [2026-12-30] — Added project-scoped `GEMINI.md` rule file

### Added
- `GEMINI.md` at `/home/archy/Code-Projs/AeroDose/GEMINI.md` enforcing:
  - Automatic `CHANGELOG.md` updates (date, changes, files, **why**) on every project edit.
  - Dossier honesty/safety boundaries (`IS_SIMULATED`, no fabricated tare/LPG values, no leak-detection claims).

### Why
- Makes Antigravity automatically load and follow the changelog and AeroDose safety rules in every future conversation whenever `/home/archy/Code-Projs/AeroDose` is opened as the workspace.

---

## [2026-12-30] — Consolidated project into `Code-Projs/AeroDose` + anchored CSV path

### Changed
- **Moved** newly built prototype from `/home/archy/Downloads/aerodose-net/` into `/home/archy/Code-Projs/AeroDose/`:
  - `wokwi/*` → `firmware/aerochip-wokwi/*`
  - `server/*` → `server/*`
  - `README.md` → `README.md`
- **Archived** original files without deleting them so old vs new implementations stay easy to compare:
  - `server.py` (original 28-line Flask receiver) → `archive/server_legacy.py`
  - `weights_log.csv` (original header-only CSV) → `data/legacy/weights_log.csv`
  - Copied `/home/archy/Downloads/Aerodose67/*` → `archive/wokwi_original/`
  - Copied `/home/archy/Downloads/AeroDose_Project_Complete_Dossier.txt` → `docs/AeroDose_Project_Dossier.txt`
- **Updated** `server/server.py` so `CSV_FILE` defaults to `<project-root>/data/aerodose_measurements.csv` (derived from `__file__`, creating `data/` automatically via `os.makedirs`).
- **Updated** `README.md` paths to match the new layout and linked `CHANGELOG.md` and `docs/AeroDose_Project_Dossier.txt`.
- **Added** `.gitignore` (excludes `.venv/`, `__pycache__/`, `*.pyc`, editor junk) and this `CHANGELOG.md`.

### Why
- Keep one clean, canonical project root inside `/home/archy/Code-Projs/AeroDose` instead of scattering code across `Downloads/` and `Code-Projs/`.
- Separate concerns cleanly (`firmware/`, `server/`, `data/`, `docs/`, `archive/`) in line with Section 8.5 of the AeroDose dossier while keeping `firmware/aerochip-wokwi/` flat so filenames still match Wokwi browser tabs 1:1.
- Prevent `server.py` from accidentally creating `aerodose_measurements.csv` inside `server/` or whatever directory the user happens to run it from — all telemetry CSVs belong in `data/`.
- Preserve originals (`archive/`, `data/legacy/`) so learning comparisons and rollback stay effortless.
- Note: Downloads backups (`Aerodose67/`, dossier `.txt`, CAD `.f3d`/`.stl`, `.pptx`, simulator `.html`) were intentionally **left intact** in `/home/archy/Downloads` rather than removed.

---

## [2026-12-30] — Built modular AeroChip networking prototype (Wi-Fi + BLE stub + 10-byte flash ring buffer) & ML-ready Flask server

### Added
- **Modular ESP32 / Wokwi firmware** (`firmware/aerochip-wokwi/`):
  - `config.h`, `types.h` — centralized configuration and decoupled `Reading` / `QualityCode` / `TransportStatus` / `QueueStats` types.
  - `sensor_hx711.h/.cpp` — 5-sample median filter, burst spread calculation, physical range / stuck-sensor / step-change detection, and explicit `AUTO_TARE_ON_BOOT` flag.
  - `time_sync.h/.cpp` — UTC NTP synchronization (IST only for display) and honest `UNSYNCED_<n>s` fallback.
  - `storage_pack.h/.cpp` — **10-byte bit-packed binary record** using explicit little-endian bit shifts/masks + **CRC-8/SMBUS** (`poly 0x07`).
  - `storage_queue.h/.cpp` — O(1) flash ring buffer (`/ring.bin` + atomic write-to-tmp/rename `/ring.hdr`) capped at `60,000` records (`600 KB`) with NVS `boot_count` and wear-safe `seq_base` blocks (1 NVS write per 1,000 readings).
  - `transport_wifi.h/.cpp` — single live POST + batch replay POST, direct HTTPS or redirect support, ngrok header, non-blocking exponential backoff.
  - `transport_ble.h/.cpp` — gated stub (`ENABLE_BLE_FALLBACK = 0`) defining the phone-bridge fallback contract for future real-hardware `NimBLE-Arduino` implementation.
  - `sketch.ino` — clean orchestrator with `Wi-Fi → BLE stub → 10-byte flash queue` fallback chain, status LED modes, GPIO25 outage button, and interactive Serial CLI (`s/o/b/d/f/t/r/c/h`).
  - `diagram.json`, `libraries.txt`, `partitions.csv` — fixed dangling `r3`/`led4` wires from original Wokwi export, added LED on `D2` + resistor + red outage button on `D25`, kept 4 MB flash with 1.375 MB `spiffs`/LittleFS partition.
- **Upgraded Flask server** (`server/`):
  - `server.py` — backwards-compatible `POST /data`, plus `/api/v1/measurements`, `/api/v1/measurements/batch`, `/api/v1/status`, `/api/v1/csv`; thread-safe writes; restart-safe deduplication; 22 ML-ready columns (`unix_ts`, `day_of_week`, `hour_float`, `sample_spread_kg`, `quality`, `source`, `transport`, `rssi_dbm`, `is_simulated`, etc.); blank `est_lpg_mass_kg` when cylinder tare is unknown.
  - `requirements.txt` (`flask>=3.0.0`) and zero-dependency `test_client.py`.

### Why
- The original single-file Wokwi sketch (`archive/wokwi_original/sketch.ino`) combined every concern in 179 lines, buffered unbounded plaintext CSV in flash, loaded the entire queue into one RAM `String` on flush, called `scale.tare()` unconditionally on every boot, hammered `WiFi.reconnect()` every 5 s, and emitted only `{timestamp, weight}`.
- Splitting into focused `.h`/`.cpp` modules makes each networking/storage concept easy to read, learn, test, and swap independently (especially moving from Wokwi to real hardware or adding BLE/Matter later).
- 10-byte bit-packing beats minimal CSV by **3.2×** and rich JSON by **~31×**, protects against flash corruption via CRC-8, and fits inside a single 20-byte BLE notification packet when BLE is added on real hardware.
- Capping `RING_MAX_RECORDS = 60,000` (`< 65,536`) mathematically guarantees unambiguous reconstruction of 16-bit sequence numbers across rollovers.
- Keeping BLE stubbed rather than calling `BLEDevice::init()` avoids Wokwi hangs/errors because Wokwi does not simulate ESP32 Bluetooth/BLE hardware.
- Adding idempotency and 22 structured columns makes the CSV safe for replayed batches and directly usable for time-aware ML modeling without fabricating tare weights or mixing simulated and real data.

---

## [2026-12-30] — Initial baseline (pre-migration)

### Baseline Files
- `archive/wokwi_original/` — Wokwi project `484775294196008961` (`sketch.ino`, `diagram.json`, `libraries.txt`, `partitions.csv`, `wokwi-project.txt`).
- `archive/server_legacy.py` — 28-line Flask receiver appending `[timestamp, weight]` to `weights_log.csv`.
- `data/legacy/weights_log.csv` — Header-only initial log (`timestamp,weight`).
- `docs/AeroDose_Project_Dossier.txt` — Master project dossier defining product vision, station/cylinder model, limitations, safety boundaries, and roadmap.

### Why Recorded
- Establishes an accurate starting point so every architectural improvement and bug fix can be traced back to the original baseline.
