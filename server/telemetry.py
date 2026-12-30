"""Thread-safe telemetry ingestion, deduplication, CSV export, and runtime cache.

Every incoming reading is:
  1. Associated with an AeroChip (auto-registering new chips with logging enabled).
  2. Checked against `logging_enabled` (two-way server -> chip pause control).
  3. Validated and enriched with IST calendar ML features and clock-drift status.
  4. Deduplicated idempotently by `(aerochip_id, boot_count, seq, measured_at)`.
  5. Persisted to SQLite (`aerodose.db`) and appended to the ML-ready CSV log.
"""

from collections import deque
import csv
from datetime import datetime
import logging
import os
import threading
import time

import config
from registry import Registry

logger = logging.getLogger("aerodose.telemetry")


def make_dedup_key(row: dict) -> tuple[str, str, str, str] | None:
    """Build an idempotency tuple to prevent duplicate writes during batch replays."""
    cid = str(row.get("aerochip_id") or row.get("station_id") or "").strip()
    boot = str(row.get("boot_count", "")).strip()
    seq = str(row.get("seq", "")).strip()
    measured_at = str(row.get("measured_at", "")).strip()
    if cid and measured_at:
        return (cid, boot, seq, measured_at)
    if cid and boot != "" and seq != "":
        return (cid, boot, seq, "")
    return None


def parse_ml_time_features(unix_ts, time_synced) -> tuple[str, str, str]:
    """Compute ML calendar features `(unix_ts, day_of_week, hour_float)` in IST (+05:30)."""
    if not time_synced or unix_ts in (None, ""):
        return "", "", ""
    try:
        ts_int = int(unix_ts)
        dt = datetime.fromtimestamp(ts_int, tz=config.IST_TZ)
        hour_float = dt.hour + (dt.minute / 60.0) + (dt.second / 3600.0)
        return str(ts_int), str(dt.weekday()), f"{hour_float:.4f}"
    except (ValueError, TypeError, OSError):
        return "", "", ""


def build_row(payload: dict, chip: dict, login_ok: bool) -> tuple[dict | None, str | None]:
    """Normalize and validate an incoming telemetry payload into a canonical CSV/DB row."""
    received_at = datetime.now(config.IST_TZ).strftime("%Y-%m-%dT%H:%M:%S+05:30")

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

    time_synced = (
        bool(payload["time_synced"])
        if "time_synced" in payload
        else not measured_at.startswith("UNSYNCED_")
    )
    unix_ts = payload.get("unix_ts")
    if unix_ts in (None, "") and time_synced:
        try:
            unix_ts = int(datetime.fromisoformat(measured_at.replace("Z", "+00:00")).timestamp())
        except ValueError:
            unix_ts = ""
    unix_ts_str, dow_str, hour_str = parse_ml_time_features(unix_ts, time_synced)

    quality = str(payload.get("quality", "OK_STABLE")).strip()
    tare = chip["tare_weight_kg"]
    tare_str = f"{tare:.2f}" if tare is not None else ""
    est_lpg_str = ""
    # Only calculate estimated remaining LPG when cylinder tare is explicitly known
    if tare is not None and quality in ("OK_STABLE", "OK_NOISY", "LEGACY_UNSPECIFIED"):
        est_lpg_str = f"{(gross_mass - tare):.2f}"

    def opt_fmt(val, fmt: str | None = None) -> str:
        if val is None or val == "":
            return ""
        return fmt.format(float(val)) if fmt else str(val)

    source_str = str(payload.get("source", "live"))
    clock_drift_str = ""
    clock_status = "unsynced"
    if time_synced and unix_ts_str != "":
        drift_s = int(time.time()) - int(unix_ts_str)
        clock_drift_str = str(drift_s)
        if source_str == "replayed":
            clock_status = "delayed_replay"
        elif abs(drift_s) > config.CLOCK_DRIFT_WARN_SECONDS:
            clock_status = "drift_warn"
        else:
            clock_status = "ok"

    return {
        "received_at_utc": received_at,
        "measured_at": measured_at,
        "unix_ts": unix_ts_str,
        "time_synced": "1" if time_synced else "0",
        "aerochip_id": chip["aerochip_id"],
        "cylinder_name": chip["cylinder_name"],
        "gross_mass_kg": f"{gross_mass:.2f}",
        "tare_weight_kg": tare_str,
        "est_lpg_kg": est_lpg_str,
        "sample_spread_kg": opt_fmt(payload.get("sample_spread_kg"), "{:.3f}"),
        "quality": quality,
        "source": source_str,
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
        "clock_drift_s": clock_drift_str,
        "clock_status": clock_status,
    }, None


class TelemetryStore:
    """In-memory hot ring buffer, dedup set, CSV appender, and dashboard TTL cache."""

    def __init__(self, registry: Registry, csv_file: str):
        self.registry = registry
        self.csv_file = csv_file
        self.lock = threading.Lock()
        self.seen_keys: set[tuple[str, str, str, str]] = set()
        self.recent_rows: deque[dict] = deque(maxlen=config.RECENT_ROWS_MAXLEN)
        self.chip_last_seen: dict[str, dict] = {}
        self.stats: dict[str, int] = {
            "rows_written": 0,
            "duplicates_skipped": 0,
            "paused_skipped": 0,
            "invalid_rejected": 0,
            "replayed_count": 0,
        }
        self._dash_cache: dict[str, tuple[float, dict]] = {}

    def invalidate_dash_cache(self) -> None:
        """Clear cached dashboard snapshots after any write or registry mutation."""
        self._dash_cache.clear()

    def get_cached_dashboard(self, cache_key: str, now_epoch: float) -> dict | None:
        """Return a fresh cached dashboard payload if still within `DASH_CACHE_TTL`."""
        entry = self._dash_cache.get(cache_key)
        if entry and (now_epoch - entry[0]) < config.DASH_CACHE_TTL:
            return entry[1]
        return None

    def set_cached_dashboard(self, cache_key: str, now_epoch: float, payload: dict) -> None:
        """Store a computed dashboard payload in the short-lived TTL cache."""
        self._dash_cache[cache_key] = (now_epoch, payload)

    def record_in_memory(self, row: dict, seen_epoch: float | None = None) -> None:
        """Append a newly ingested row to the bounded chart buffer and last-seen map."""
        self.recent_rows.append(row)
        if row.get("source") == "replayed":
            self.stats["replayed_count"] += 1

        cid = row.get("aerochip_id", "")
        if not cid:
            return
        if seen_epoch is None:
            try:
                iso = row.get("received_at_utc", "").replace("Z", "+00:00")
                seen_epoch = datetime.fromisoformat(iso).timestamp()
            except ValueError:
                seen_epoch = time.time()

        prev = self.chip_last_seen.get(cid)
        self.chip_last_seen[cid] = {
            "row": row,
            "last_seen_epoch": seen_epoch,
            "packet_count": (prev["packet_count"] + 1) if prev else 1,
        }

    def _ensure_csv_header(self) -> None:
        """Create the CSV file or migrate legacy column headers in place."""
        os.makedirs(os.path.dirname(self.csv_file), exist_ok=True)
        if not os.path.exists(self.csv_file) or os.path.getsize(self.csv_file) == 0:
            with open(self.csv_file, "w", newline="", encoding="utf-8") as f:
                csv.DictWriter(f, fieldnames=config.CSV_COLUMNS).writeheader()
            return

        with open(self.csv_file, "r", newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            existing_fields = reader.fieldnames or []
            existing_rows = list(reader) if existing_fields != config.CSV_COLUMNS else []

        if existing_fields == config.CSV_COLUMNS:
            return

        logger.info("Migrating CSV header schema -> canonical %d columns", len(config.CSV_COLUMNS))
        with open(self.csv_file, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=config.CSV_COLUMNS)
            writer.writeheader()
            for ex in existing_rows:
                writer.writerow({
                    "received_at_utc": ex.get("received_at_utc", ""),
                    "measured_at": ex.get("measured_at", ""),
                    "unix_ts": ex.get("unix_ts", ""),
                    "time_synced": ex.get("time_synced", "0"),
                    "aerochip_id": ex.get("aerochip_id") or ex.get("station_id") or "",
                    "cylinder_name": ex.get("cylinder_name") or ex.get("cylinder_id") or "",
                    "gross_mass_kg": ex.get("gross_mass_kg", ""),
                    "tare_weight_kg": ex.get("tare_weight_kg") or ex.get("tare_mass_kg") or "",
                    "est_lpg_kg": ex.get("est_lpg_kg") or ex.get("est_lpg_mass_kg") or "",
                    "sample_spread_kg": ex.get("sample_spread_kg", ""),
                    "quality": ex.get("quality", ""),
                    "source": ex.get("source", ""),
                    "transport": ex.get("transport", ""),
                    "rssi_dbm": ex.get("rssi_dbm", ""),
                    "seq": ex.get("seq", ""),
                    "boot_count": ex.get("boot_count", ""),
                    "queue_depth": ex.get("queue_depth", ""),
                    "dropped_count": ex.get("dropped_count", ""),
                    "is_simulated": ex.get("is_simulated", "1"),
                    "day_of_week": ex.get("day_of_week", ""),
                    "hour_float": ex.get("hour_float", ""),
                    "login_ok": ex.get("login_ok", "0"),
                    "clock_drift_s": ex.get("clock_drift_s", ""),
                    "clock_status": ex.get("clock_status", "unknown"),
                })

    def init_state(self) -> None:
        """Hydrate persistent counters, dedup keys, and recent rows on server startup."""
        self._ensure_csv_header()

        persisted = self.registry.get_persistent_stats()
        self.stats.update(persisted)
        self.seen_keys.update(self.registry.load_all_dedup_keys())
        for row in self.registry.load_recent_measurements(limit=config.RECENT_ROWS_MAXLEN):
            self.record_in_memory(row)
        # Re-sync replayed_count so historical replay rows loaded above aren't double-counted
        self.stats["replayed_count"] = persisted["replayed_count"]

        with open(self.csv_file, "r", newline="", encoding="utf-8") as f:
            for existing in csv.DictReader(f):
                normalized = {
                    **existing,
                    "aerochip_id": existing.get("aerochip_id") or existing.get("station_id") or "",
                }
                key = make_dedup_key(normalized)
                if key is not None:
                    self.seen_keys.add(key)

        logger.info(
            "State hydrated: rows_written=%d, dedup_keys=%d, recent_rows=%d",
            self.stats["rows_written"],
            len(self.seen_keys),
            len(self.recent_rows),
        )

    def ingest_records(
        self, records: list[dict], aerochip_id: str, presented_key: str | None
    ) -> tuple[dict, int]:
        """Validate, deduplicate, and persist a single or batched list of telemetry records."""
        chip, login_ok = self.registry.ensure_chip_online(aerochip_id, presented_key)

        # Always keep last_seen_at fresh even when logging is paused (two-way control)
        if not chip["logging_enabled"]:
            with self.lock:
                self.stats["paused_skipped"] += len(records)
            self.registry.inc_stat("paused_skipped", len(records))
            return {
                "status": "paused",
                "aerochip_id": chip["aerochip_id"],
                "cylinder_name": chip["cylinder_name"],
                "logging_enabled": False,
                "server_unix_ts": int(time.time()),
                "saved": 0,
                "duplicates": 0,
                "errors": [],
            }, 200

        saved = 0
        duplicates = 0
        errors = []
        rows_to_write: list[dict] = []

        # Build & deduplicate under lock, then append to CSV atomically per batch
        with self.lock:
            for idx, rec in enumerate(records):
                if not isinstance(rec, dict):
                    errors.append({"index": idx, "error": "record must be JSON object"})
                    self.stats["invalid_rejected"] += 1
                    self.registry.inc_stat("invalid_rejected", 1)
                    continue

                row, err = build_row(rec, chip, login_ok)
                if err is not None:
                    errors.append({"index": idx, "error": err})
                    self.stats["invalid_rejected"] += 1
                    self.registry.inc_stat("invalid_rejected", 1)
                    continue

                key = make_dedup_key(row)
                if key is not None and key in self.seen_keys:
                    duplicates += 1
                    self.stats["duplicates_skipped"] += 1
                    self.registry.inc_stat("duplicates_skipped", 1)
                    continue

                if key is not None:
                    self.seen_keys.add(key)
                rows_to_write.append(row)
                self.record_in_memory(row, seen_epoch=time.time())
                try:
                    self.registry.store_measurement(row)
                except Exception as db_err:
                    logger.warning("SQLite store_measurement failed for %s: %s", aerochip_id, db_err)
                saved += 1
                self.stats["rows_written"] += 1

            if rows_to_write:
                self.invalidate_dash_cache()
                with open(self.csv_file, "a", newline="", encoding="utf-8") as f:
                    csv.DictWriter(f, fieldnames=config.CSV_COLUMNS).writerows(rows_to_write)

        return {
            "status": "ok",
            "aerochip_id": chip["aerochip_id"],
            "cylinder_name": chip["cylinder_name"],
            "logging_enabled": True,
            "login_ok": login_ok,
            "server_unix_ts": int(time.time()),
            "saved": saved,
            "duplicates": duplicates,
            "errors": errors,
        }, 200
