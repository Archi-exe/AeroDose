"""
AeroDose Simple Registry & Userbase (SQLite — 3 readable tables!)

Tables in data/aerodose.db (open anytime in DB Browser for SQLite or `sqlite3`):
  1. users         -> user_id, name, email, password_hash, created_at
  2. aerochips     -> aerochip_id, chip_name, chip_key, owner_email,
                      cylinder_name, tare_weight_kg, logging_enabled,
                      created_at, last_seen_at
  3. measurements  -> every logged weight reading tagged with aerochip_id & cylinder_name

Design choices (kept deliberately simple & readable for prototyping):
  - No eFuse MAC locking yet.
  - Same simple credentials (`aerochip_id` + `chip_key`) work both on the chip
    AND inside its QR pairing link: `aerodose://pair?id=meow00&key=...`
  - Auto-starts logging as soon as any AeroChip comes online (`logging_enabled = 1`).
  - Stays logging until the user clicks Stop Logging (`logging_enabled = 0`) or the
    chip loses power/battery.
"""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import math
import os
import re
import secrets
import sqlite3
import threading
import urllib.parse

ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{1,47}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
IST_TZ = timezone(timedelta(hours=5, minutes=30))


def _validate_tare_kg(val) -> float | None:
    """Validate optional cylinder tare mass (finite, non-negative, <= 250 kg)."""
    if val in (None, ""):
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        raise ValueError("tare_weight_kg must be a number")
    if not math.isfinite(num) or num < 0 or num > 250:
        raise ValueError("tare_weight_kg must be between 0 and 250 kg")
    return num


def utc_now_iso() -> str:
    """Return current server timestamp formatted in IST (+05:30).

    Retains the legacy function name for compatibility with older callers.
    """
    return datetime.now(IST_TZ).strftime("%Y-%m-%dT%H:%M:%S+05:30")


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1)
    return f"scrypt${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, salt_hex, dk_hex = stored.split("$", 2)
        if scheme != "scrypt":
            return False
        actual = hashlib.scrypt(password.encode("utf-8"), salt=bytes.fromhex(salt_hex), n=2**14, r=8, p=1)
        return hmac.compare_digest(actual, bytes.fromhex(dk_hex))
    except Exception:
        return False


def build_qr_uri(aerochip_id: str, chip_key: str) -> str:
    qs = urllib.parse.urlencode({"id": aerochip_id, "key": chip_key})
    return f"aerodose://pair?{qs}"


class Registry:
    def __init__(self, db_path: str):
        self.db_path = os.path.abspath(db_path)
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        self._lock = threading.Lock()
        self._init_schema()

    @contextmanager
    def _connect(self):
        """Yield a tuned WAL-mode SQLite connection and always commit/rollback + close it."""
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA temp_store=MEMORY;")
        conn.execute("PRAGMA cache_size=-8000;")
        conn.execute("PRAGMA busy_timeout=10000;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    user_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    initials TEXT NOT NULL DEFAULT '',
                    email TEXT UNIQUE NOT NULL,
                    role TEXT NOT NULL DEFAULT 'customer',
                    password_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS aerochips (
                    aerochip_id TEXT PRIMARY KEY,
                    chip_name TEXT NOT NULL DEFAULT '',
                    chip_key TEXT NOT NULL,
                    owner_email TEXT DEFAULT '',
                    cylinder_name TEXT NOT NULL DEFAULT 'Unassigned Cylinder',
                    tare_weight_kg REAL,
                    logging_enabled INTEGER NOT NULL DEFAULT 1,
                    removed_at TEXT,
                    undo_until TEXT,
                    previous_owner_email TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    last_seen_at TEXT
                );

                CREATE TABLE IF NOT EXISTS measurements (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    received_at_utc TEXT NOT NULL,
                    measured_at TEXT NOT NULL,
                    unix_ts INTEGER,
                    time_synced INTEGER NOT NULL,
                    aerochip_id TEXT NOT NULL,
                    cylinder_name TEXT,
                    gross_mass_kg REAL NOT NULL,
                    tare_weight_kg REAL,
                    est_lpg_kg REAL,
                    sample_spread_kg REAL,
                    quality TEXT,
                    source TEXT,
                    transport TEXT,
                    rssi_dbm INTEGER,
                    seq INTEGER,
                    boot_count INTEGER,
                    queue_depth INTEGER,
                    dropped_count INTEGER,
                    is_simulated INTEGER NOT NULL DEFAULT 1,
                    login_ok INTEGER NOT NULL DEFAULT 0,
                    clock_drift_s INTEGER,
                    clock_status TEXT DEFAULT 'unknown'
                );

                CREATE TABLE IF NOT EXISTS server_stats (
                    key TEXT PRIMARY KEY,
                    value INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS password_reset_tokens (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    email TEXT NOT NULL,
                    code_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    used INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS app_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )
            # Safe migration for existing DBs created before initials existed
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
            if "initials" not in cols:
                conn.execute("ALTER TABLE users ADD COLUMN initials TEXT NOT NULL DEFAULT ''")
            if "role" not in cols:
                conn.execute("ALTER TABLE users ADD COLUMN role TEXT NOT NULL DEFAULT 'customer'")
            chip_cols = {r["name"] for r in conn.execute("PRAGMA table_info(aerochips)").fetchall()}
            if "removed_at" not in chip_cols:
                conn.execute("ALTER TABLE aerochips ADD COLUMN removed_at TEXT")
            if "undo_until" not in chip_cols:
                conn.execute("ALTER TABLE aerochips ADD COLUMN undo_until TEXT")
            if "previous_owner_email" not in chip_cols:
                conn.execute("ALTER TABLE aerochips ADD COLUMN previous_owner_email TEXT DEFAULT ''")
            meas_cols = {r["name"] for r in conn.execute("PRAGMA table_info(measurements)").fetchall()}
            if "clock_drift_s" not in meas_cols:
                conn.execute("ALTER TABLE measurements ADD COLUMN clock_drift_s INTEGER")
            if "clock_status" not in meas_cols:
                conn.execute("ALTER TABLE measurements ADD COLUMN clock_status TEXT DEFAULT 'unknown'")

            # LLD optimization: secondary indexes eliminate full table scans on hot paths
            conn.executescript(
                """
                CREATE INDEX IF NOT EXISTS idx_meas_chip_ts
                    ON measurements(aerochip_id, unix_ts DESC, id DESC);
                CREATE INDEX IF NOT EXISTS idx_meas_unix_ts
                    ON measurements(unix_ts);
                CREATE INDEX IF NOT EXISTS idx_meas_source
                    ON measurements(source);
                CREATE INDEX IF NOT EXISTS idx_chips_owner
                    ON aerochips(lower(owner_email), removed_at);
                CREATE INDEX IF NOT EXISTS idx_reset_email_active
                    ON password_reset_tokens(lower(email), used, expires_at);
                """
            )

    # ------------------------------------------------------------------ Users
    def create_user(self, name: str, email: str, password: str, initials: str = "", role: str = "customer") -> dict:
        name = (name or "").strip()
        email = (email or "").strip().lower()
        initials = (initials or "").strip().upper()
        role = (role or "customer").strip().lower()
        if role not in ("owner", "customer"):
            raise ValueError("role must be 'owner' or 'customer'")
        if not initials and name:
            parts = [p for p in name.split() if p]
            initials = "".join(p[0] for p in parts[:3]).upper() if len(parts) > 1 else name[:2].upper()
        if len(name) < 2:
            raise ValueError("name must be at least 2 characters")
        if not EMAIL_RE.match(email):
            raise ValueError("Please enter a valid email")
        if len(password or "") < 4:
            raise ValueError("password must be at least 4 characters")

        user_id = f"user_{secrets.token_hex(4)}"
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            try:
                conn.execute(
                    "INSERT INTO users (user_id, name, initials, email, role, password_hash, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (user_id, name, initials, email, role, hash_password(password), now),
                )
            except sqlite3.IntegrityError:
                raise ValueError(f"Email '{email}' is already registered")
        return {"user_id": user_id, "name": name, "initials": initials, "email": email, "role": role, "created_at": now}

    def list_users(self) -> list[dict]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT user_id, name, initials, email, role, created_at FROM users ORDER BY created_at DESC"
            ).fetchall()
            return [dict(r) for r in rows]

    def set_user_role(self, email: str, role: str) -> None:
        if role not in ("owner", "customer"):
            raise ValueError("role must be 'owner' or 'customer'")
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE users SET role = ? WHERE lower(email) = lower(?)", (role, email))

    def verify_user_login(self, identifier: str, password: str) -> dict | None:
        ident = (identifier or "").strip()
        if not ident or not password:
            return None
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM users
                WHERE lower(email) = lower(?)
                   OR upper(initials) = upper(?)
                   OR lower(name) = lower(?)
                """,
                (ident, ident, ident),
            ).fetchall()
            for row in rows:
                if verify_password(password, row["password_hash"]):
                    return {
                        "user_id": row["user_id"],
                        "name": row["name"],
                        "initials": row["initials"],
                        "email": row["email"],
                        "role": row["role"] or "customer",
                    }
            return None

    # -------------------------------------------------------------- AeroChips
    def _decorate_chip(self, row: sqlite3.Row) -> dict:
        d = dict(row)
        d["logging_enabled"] = bool(d["logging_enabled"])
        d["qr_uri"] = build_qr_uri(d["aerochip_id"], d["chip_key"])
        return d

    def create_chip(
        self,
        aerochip_id: str,
        chip_name: str = "",
        chip_key: str = "",
        owner_email: str = "",
        cylinder_name: str = "Unassigned Cylinder",
        tare_weight_kg: float | None = None,
        logging_enabled: bool = True,
    ) -> dict:
        aerochip_id = (aerochip_id or "").strip()
        if not ID_RE.match(aerochip_id):
            raise ValueError("aerochip_id must be 2-48 chars (letters, digits, '-' or '_')")
        chip_name = (chip_name or aerochip_id).strip()[:64]
        chip_key = (chip_key or "").strip() or secrets.token_hex(4).upper()
        owner_email = (owner_email or "").strip().lower()
        cylinder_name = (cylinder_name or "Unassigned Cylinder").strip()[:64]
        tare_weight_kg = _validate_tare_kg(tare_weight_kg)
        now = utc_now_iso()

        with self._lock, self._connect() as conn:
            try:
                conn.execute(
                    """
                    INSERT INTO aerochips (
                        aerochip_id, chip_name, chip_key, owner_email,
                        cylinder_name, tare_weight_kg, logging_enabled, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        aerochip_id,
                        chip_name,
                        chip_key,
                        owner_email,
                        cylinder_name,
                        tare_weight_kg,
                        1 if logging_enabled else 0,
                        now,
                    ),
                )
            except sqlite3.IntegrityError:
                raise ValueError(f"AeroChip '{aerochip_id}' already exists")
            row = conn.execute("SELECT * FROM aerochips WHERE aerochip_id = ?", (aerochip_id,)).fetchone()
            return self._decorate_chip(row)

    def ensure_chip_online(
        self,
        aerochip_id: str,
        presented_key: str | None = None,
        default_cylinder_name: str = "Unassigned Cylinder",
    ) -> tuple[dict, bool]:
        """
        Called every time an AeroChip sends a reading:
          - If it's brand new, auto-registers it with logging_enabled = 1 (auto-log!).
          - Updates last_seen_at.
          - Returns (chip_dict, login_ok).
        """
        aerochip_id = (aerochip_id or "").strip() or "unknown-chip"
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM aerochips WHERE aerochip_id = ?", (aerochip_id,)).fetchone()
            if not row:
                new_key = (presented_key or "").strip() or secrets.token_hex(4).upper()
                conn.execute(
                    """
                    INSERT INTO aerochips (
                        aerochip_id, chip_name, chip_key, owner_email,
                        cylinder_name, tare_weight_kg, logging_enabled,
                        created_at, last_seen_at
                    ) VALUES (?, ?, ?, '', ?, NULL, 1, ?, ?)
                    """,
                    (aerochip_id, aerochip_id, new_key, default_cylinder_name, now, now),
                )
                row = conn.execute("SELECT * FROM aerochips WHERE aerochip_id = ?", (aerochip_id,)).fetchone()
                return self._decorate_chip(row), bool(presented_key)

            conn.execute("UPDATE aerochips SET last_seen_at = ? WHERE aerochip_id = ?", (now, aerochip_id))
            row = conn.execute("SELECT * FROM aerochips WHERE aerochip_id = ?", (aerochip_id,)).fetchone()
            login_ok = bool(presented_key) and hmac.compare_digest(presented_key.strip(), row["chip_key"])
            return self._decorate_chip(row), login_ok

    def get_chip(self, aerochip_id: str) -> dict | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM aerochips WHERE aerochip_id = ?", (aerochip_id,)).fetchone()
            return self._decorate_chip(row) if row else None

    def list_chips(self) -> list[dict]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM aerochips ORDER BY created_at ASC").fetchall()
            return [self._decorate_chip(r) for r in rows]

    def list_chips_for_owner(self, owner_email: str) -> list[dict]:
        owner_email = (owner_email or "").strip().lower()
        if not owner_email:
            return []
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM aerochips WHERE lower(owner_email) = ? AND removed_at IS NULL ORDER BY created_at ASC",
                (owner_email,),
            ).fetchall()
            return [self._decorate_chip(r) for r in rows]

    def list_removed_chips_for_owner(self, owner_email: str) -> list[dict]:
        owner_email = (owner_email or "").strip().lower()
        if not owner_email:
            return []
        now_iso = utc_now_iso()
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM aerochips
                WHERE lower(previous_owner_email) = ?
                  AND removed_at IS NOT NULL
                  AND undo_until > ?
                ORDER BY removed_at DESC
                """,
                (owner_email, now_iso),
            ).fetchall()
            return [self._decorate_chip(r) for r in rows]

    def soft_remove_chip_from_owner(self, aerochip_id: str, owner_email: str, undo_days: int = 7) -> dict:
        now = datetime.now(IST_TZ)
        removed_at = now.strftime("%Y-%m-%dT%H:%M:%S+05:30")
        undo_until = (now + timedelta(days=undo_days)).strftime("%Y-%m-%dT%H:%M:%S+05:30")
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE aerochips
                SET previous_owner_email = owner_email,
                    owner_email = '',
                    removed_at = ?,
                    undo_until = ?
                WHERE aerochip_id = ? AND lower(owner_email) = lower(?)
                """,
                (removed_at, undo_until, aerochip_id, owner_email),
            )
            if cur.rowcount == 0:
                raise ValueError("AeroChip not found in your profile")
            row = conn.execute("SELECT * FROM aerochips WHERE aerochip_id = ?", (aerochip_id,)).fetchone()
            return self._decorate_chip(row)

    def undo_remove_chip(self, aerochip_id: str, owner_email: str) -> dict:
        now_iso = utc_now_iso()
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE aerochips
                SET owner_email = previous_owner_email,
                    previous_owner_email = '',
                    removed_at = NULL,
                    undo_until = NULL
                WHERE aerochip_id = ?
                  AND lower(previous_owner_email) = lower(?)
                  AND undo_until > ?
                """,
                (aerochip_id, owner_email, now_iso),
            )
            if cur.rowcount == 0:
                raise ValueError("Undo window expired or chip not found")
            row = conn.execute("SELECT * FROM aerochips WHERE aerochip_id = ?", (aerochip_id,)).fetchone()
            return self._decorate_chip(row)

    def change_user_password(self, email: str, current_password: str, new_password: str) -> None:
        if len(new_password or "") < 4:
            raise ValueError("New password must be at least 4 characters")
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE lower(email) = lower(?)", (email,)).fetchone()
            if not row or not verify_password(current_password or "", row["password_hash"]):
                raise ValueError("Current password is incorrect")
            conn.execute(
                "UPDATE users SET password_hash = ? WHERE user_id = ?",
                (hash_password(new_password), row["user_id"]),
            )

    def _find_user_row(self, conn: sqlite3.Connection, identifier: str) -> sqlite3.Row | None:
        ident = (identifier or "").strip()
        if not ident:
            return None
        return conn.execute(
            """
            SELECT * FROM users
            WHERE lower(email) = lower(?)
               OR upper(initials) = upper(?)
               OR lower(name) = lower(?)
            LIMIT 1
            """,
            (ident, ident, ident),
        ).fetchone()

    def create_password_reset(self, identifier: str, ttl_minutes: int = 15) -> dict:
        with self._lock, self._connect() as conn:
            user = self._find_user_row(conn, identifier)
            if not user:
                raise ValueError("No account matches those initials, name, or email.")
            code = f"{secrets.randbelow(900000) + 100000}"
            code_hash = hash_password(code)
            now = datetime.now(IST_TZ)
            created_at = now.strftime("%Y-%m-%dT%H:%M:%S+05:30")
            expires_at = (now + timedelta(minutes=ttl_minutes)).strftime("%Y-%m-%dT%H:%M:%S+05:30")
            conn.execute(
                "UPDATE password_reset_tokens SET used = 1 WHERE lower(email) = lower(?) AND used = 0",
                (user["email"],),
            )
            conn.execute(
                """
                INSERT INTO password_reset_tokens (email, code_hash, created_at, expires_at, used)
                VALUES (?, ?, ?, ?, 0)
                """,
                (user["email"], code_hash, created_at, expires_at),
            )
            return {
                "email": user["email"],
                "name": user["name"],
                "initials": user["initials"],
                "code": code,
                "expires_at": expires_at,
                "ttl_minutes": ttl_minutes,
            }

    def reset_password_with_code(self, identifier: str, code: str, new_password: str) -> dict:
        code = (code or "").strip()
        if not code or len(code) != 6 or not code.isdigit():
            raise ValueError("Enter the 6-digit numeric reset code.")
        if len(new_password or "") < 4:
            raise ValueError("New password must be at least 4 characters.")
        now_iso = utc_now_iso()
        with self._lock, self._connect() as conn:
            user = self._find_user_row(conn, identifier)
            if not user:
                raise ValueError("Account not found for that identifier.")
            tok = conn.execute(
                """
                SELECT * FROM password_reset_tokens
                WHERE lower(email) = lower(?) AND used = 0 AND expires_at > ?
                ORDER BY id DESC LIMIT 1
                """,
                (user["email"], now_iso),
            ).fetchone()
            if not tok or not verify_password(code, tok["code_hash"]):
                raise ValueError("Invalid or expired reset code.")
            conn.execute(
                "UPDATE users SET password_hash = ? WHERE user_id = ?",
                (hash_password(new_password), user["user_id"]),
            )
            conn.execute("UPDATE password_reset_tokens SET used = 1 WHERE id = ?", (tok["id"],))
            return {"email": user["email"], "name": user["name"], "initials": user["initials"]}

    def get_setting(self, key: str, default: str = "") -> str:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
            return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO app_settings (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, str(value)),
            )

    def get_chip_measurement_counts(self) -> dict[str, int]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT aerochip_id, COUNT(*) AS cnt FROM measurements GROUP BY aerochip_id"
            ).fetchall()
            return {r["aerochip_id"]: int(r["cnt"]) for r in rows}

    def get_activity_calendar(self, aerochip_ids: list[str] | None, tz_offset_min: int = 330) -> dict:
        """Bucket measurement counts per local YYYY-MM-DD date inside SQLite via GROUP BY."""
        if aerochip_ids is not None and not aerochip_ids:
            return {"days": {}, "years": [], "max_count": 0, "total": 0, "min_date": None, "max_date": None}

        tz_offset_sec = int(tz_offset_min) * 60
        where_clause = ""
        params: list = [tz_offset_sec]
        if aerochip_ids is not None:
            placeholders = ",".join("?" for _ in aerochip_ids)
            where_clause = f"WHERE aerochip_id IN ({placeholders})"
            params.extend(aerochip_ids)

        sql = f"""
            SELECT COALESCE(
                       CASE WHEN unix_ts IS NOT NULL AND unix_ts > 0
                            THEN strftime('%Y-%m-%d', unix_ts + ?, 'unixepoch')
                       END,
                       CASE WHEN length(measured_at) >= 10
                                 AND substr(measured_at, 5, 1) = '-'
                                 AND substr(measured_at, 8, 1) = '-'
                            THEN substr(measured_at, 1, 10)
                       END
                   ) AS day_str,
                   COUNT(*) AS cnt
            FROM measurements
            {where_clause}
            GROUP BY day_str
            HAVING day_str IS NOT NULL
            ORDER BY day_str ASC
        """
        with self._lock, self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()

        days: dict[str, int] = {r["day_str"]: int(r["cnt"]) for r in rows}
        sorted_dates = list(days.keys())
        years = sorted({int(d[:4]) for d in sorted_dates})
        max_count = max(days.values()) if days else 0
        return {
            "days": days,
            "years": years,
            "max_count": max_count,
            "total": sum(days.values()),
            "min_date": sorted_dates[0] if sorted_dates else None,
            "max_date": sorted_dates[-1] if sorted_dates else None,
        }

    def get_measurements_for_date(
        self,
        aerochip_ids: list[str] | None,
        target_date: str,
        tz_offset_min: int = 330,
        limit: int = 600,
    ) -> list[dict]:
        """Return chronological readings strictly matching target_date (YYYY-MM-DD) in given tz offset."""
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", target_date or ""):
            raise ValueError("date must be YYYY-MM-DD")
        if aerochip_ids is not None and not aerochip_ids:
            return []

        tz = timezone(timedelta(minutes=int(tz_offset_min)))
        dt_start = datetime.strptime(target_date, "%Y-%m-%d").replace(tzinfo=tz)
        ts_start = int(dt_start.timestamp())
        ts_end = ts_start + 86400

        sql = """
            SELECT received_at_utc, measured_at, unix_ts, time_synced,
                   aerochip_id, cylinder_name, gross_mass_kg, tare_weight_kg,
                   est_lpg_kg, sample_spread_kg, quality, source, transport,
                   rssi_dbm, seq, boot_count, clock_drift_s, clock_status
            FROM measurements
            WHERE ((unix_ts IS NOT NULL AND unix_ts >= ? AND unix_ts < ?)
                   OR (unix_ts IS NULL AND substr(measured_at, 1, 10) = ?))
        """
        params: list = [ts_start, ts_end, target_date]
        if aerochip_ids is not None:
            placeholders = ",".join("?" for _ in aerochip_ids)
            sql += f" AND aerochip_id IN ({placeholders})"
            params.extend(aerochip_ids)
        sql += " ORDER BY COALESCE(unix_ts, 0) ASC, id ASC LIMIT ?"
        params.append(int(limit))

        with self._lock, self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def get_recent_measurements(self, aerochip_id: str, limit: int = 80) -> list[dict]:
        """Fetch latest readings for one chip using `idx_meas_chip_ts` (no temp sort)."""
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT measured_at, unix_ts, time_synced, aerochip_id, cylinder_name,
                       gross_mass_kg, tare_weight_kg, est_lpg_kg, quality, source
                FROM measurements
                WHERE aerochip_id = ?
                ORDER BY unix_ts DESC, id DESC
                LIMIT ?
                """,
                (aerochip_id, limit),
            ).fetchall()
            out = [dict(r) for r in reversed(rows)]
            # Guarantee strictly chronological order when synced timestamps exist
            out.sort(key=lambda r: (0 if r.get("unix_ts") else 1, int(r["unix_ts"] or 0)))
            return out

    def get_recent_measurements_batch(
        self, aerochip_ids: list[str], limit_per_chip: int = 80
    ) -> dict[str, list[dict]]:
        """Fetch latest readings for multiple chips on one connection using `idx_meas_chip_ts`.

        Uses N indexed `LIMIT ?` seeks rather than `ROW_NUMBER() OVER (...)` because SQLite
        short-circuits each indexed seek at `limit_per_chip` rows — O(chips * limit) instead
        of scanning all historical rows per partition.
        """
        result: dict[str, list[dict]] = {cid: [] for cid in aerochip_ids}
        if not aerochip_ids:
            return result
        sql = """
            SELECT measured_at, unix_ts, time_synced, aerochip_id, cylinder_name,
                   gross_mass_kg, tare_weight_kg, est_lpg_kg, quality, source
            FROM measurements
            WHERE aerochip_id = ?
            ORDER BY unix_ts DESC, id DESC
            LIMIT ?
        """
        lim = int(limit_per_chip)
        with self._lock, self._connect() as conn:
            for cid in aerochip_ids:
                rows = conn.execute(sql, (cid, lim)).fetchall()
                items = [dict(r) for r in reversed(rows)]
                items.sort(key=lambda r: (0 if r.get("unix_ts") else 1, int(r["unix_ts"] or 0)))
                result[cid] = items
        return result

    def update_chip(self, aerochip_id: str, fields: dict) -> dict:
        allowed = {}
        if "chip_name" in fields:
            allowed["chip_name"] = str(fields["chip_name"]).strip()[:64] or aerochip_id
        if "chip_key" in fields and str(fields["chip_key"]).strip():
            allowed["chip_key"] = str(fields["chip_key"]).strip()[:64]
        if "owner_email" in fields:
            allowed["owner_email"] = str(fields["owner_email"]).strip().lower()
        if "cylinder_name" in fields:
            allowed["cylinder_name"] = str(fields["cylinder_name"]).strip()[:64] or "Unassigned Cylinder"
        if "tare_weight_kg" in fields:
            allowed["tare_weight_kg"] = _validate_tare_kg(fields["tare_weight_kg"])
        if "logging_enabled" in fields:
            allowed["logging_enabled"] = 1 if bool(fields["logging_enabled"]) else 0
        if "removed_at" in fields:
            allowed["removed_at"] = fields["removed_at"]
        if "undo_until" in fields:
            allowed["undo_until"] = fields["undo_until"]
        if "previous_owner_email" in fields:
            allowed["previous_owner_email"] = fields["previous_owner_email"]

        if not allowed:
            chip = self.get_chip(aerochip_id)
            if not chip:
                raise ValueError(f"Unknown AeroChip '{aerochip_id}'")
            return chip

        sets = ", ".join(f"{k} = ?" for k in allowed.keys())
        params = list(allowed.values()) + [aerochip_id]
        with self._lock, self._connect() as conn:
            cur = conn.execute(f"UPDATE aerochips SET {sets} WHERE aerochip_id = ?", params)
            if cur.rowcount == 0:
                raise ValueError(f"Unknown AeroChip '{aerochip_id}'")
            row = conn.execute("SELECT * FROM aerochips WHERE aerochip_id = ?", (aerochip_id,)).fetchone()
            return self._decorate_chip(row)

    def delete_chip(self, aerochip_id: str) -> None:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM aerochips WHERE aerochip_id = ?", (aerochip_id,))
            if cur.rowcount == 0:
                raise ValueError(f"Unknown AeroChip '{aerochip_id}'")

    def verify_chip_login(self, aerochip_id: str, chip_key: str) -> dict | None:
        chip = self.get_chip((aerochip_id or "").strip())
        if not chip or not chip_key:
            return None
        if hmac.compare_digest(chip_key.strip(), chip["chip_key"]):
            return chip
        return None

    # ----------------------------------------------------------- Measurements
    def store_measurement(self, row: dict) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO measurements (
                    received_at_utc, measured_at, unix_ts, time_synced,
                    aerochip_id, cylinder_name, gross_mass_kg, tare_weight_kg,
                    est_lpg_kg, sample_spread_kg, quality, source, transport,
                    rssi_dbm, seq, boot_count, queue_depth, dropped_count,
                    is_simulated, login_ok, clock_drift_s, clock_status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["received_at_utc"],
                    row["measured_at"],
                    int(row["unix_ts"]) if row.get("unix_ts") else None,
                    int(row.get("time_synced", 0)),
                    row["aerochip_id"],
                    row.get("cylinder_name") or None,
                    float(row["gross_mass_kg"]),
                    float(row["tare_weight_kg"]) if row.get("tare_weight_kg") not in (None, "") else None,
                    float(row["est_lpg_kg"]) if row.get("est_lpg_kg") not in (None, "") else None,
                    float(row["sample_spread_kg"]) if row.get("sample_spread_kg") not in (None, "") else None,
                    row.get("quality"),
                    row.get("source"),
                    row.get("transport"),
                    int(row["rssi_dbm"]) if row.get("rssi_dbm") not in (None, "") else None,
                    int(row["seq"]) if row.get("seq") not in (None, "") else None,
                    int(row["boot_count"]) if row.get("boot_count") not in (None, "") else None,
                    int(row["queue_depth"]) if row.get("queue_depth") not in (None, "") else None,
                    int(row["dropped_count"]) if row.get("dropped_count") not in (None, "") else None,
                    int(row.get("is_simulated", 1)),
                    int(row.get("login_ok", 0)),
                    int(row["clock_drift_s"]) if row.get("clock_drift_s") not in (None, "") else None,
                    row.get("clock_status", "unknown"),
                ),
            )

    def inc_stat(self, key: str, delta: int = 1) -> None:
        if delta == 0:
            return
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO server_stats (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = server_stats.value + excluded.value
                """,
                (key, delta),
            )

    def get_persistent_stats(self) -> dict:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT key, value FROM server_stats").fetchall()
            stats_map = {r["key"]: int(r["value"]) for r in rows}
            total = conn.execute("SELECT COUNT(*) AS c FROM measurements").fetchone()["c"]
            replayed = conn.execute(
                "SELECT COUNT(*) AS c FROM measurements WHERE source = 'replayed'"
            ).fetchone()["c"]
            return {
                "rows_written": int(total),
                "replayed_count": int(replayed),
                "duplicates_skipped": stats_map.get("duplicates_skipped", 0),
                "paused_skipped": stats_map.get("paused_skipped", 0),
                "invalid_rejected": stats_map.get("invalid_rejected", 0),
            }

    def load_all_dedup_keys(self) -> set[tuple[str, str, str, str]]:
        keys: set[tuple[str, str, str, str]] = set()
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT aerochip_id, boot_count, seq, measured_at FROM measurements"
            ).fetchall()
            for r in rows:
                cid = (r["aerochip_id"] or "").strip()
                boot = "" if r["boot_count"] is None else str(r["boot_count"])
                seq = "" if r["seq"] is None else str(r["seq"])
                m_at = (r["measured_at"] or "").strip()
                if cid and m_at:
                    keys.add((cid, boot, seq, m_at))
                elif cid and boot != "" and seq != "":
                    keys.add((cid, boot, seq, ""))
        return keys

    def load_recent_measurements(self, limit: int = 500) -> list[dict]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT received_at_utc, measured_at, unix_ts, time_synced,
                       aerochip_id, cylinder_name, gross_mass_kg, tare_weight_kg,
                       est_lpg_kg, sample_spread_kg, quality, source, transport,
                       rssi_dbm, seq, boot_count, queue_depth, dropped_count,
                       is_simulated, login_ok, clock_drift_s, clock_status
                FROM measurements
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            out = []
            for r in reversed(rows):
                d = dict(r)
                for k in ("unix_ts", "tare_weight_kg", "est_lpg_kg", "sample_spread_kg",
                          "rssi_dbm", "seq", "boot_count", "queue_depth", "dropped_count", "clock_drift_s"):
                    d[k] = "" if d[k] is None else str(d[k])
                d["gross_mass_kg"] = f"{float(d['gross_mass_kg']):.2f}"
                d["time_synced"] = str(d["time_synced"])
                d["is_simulated"] = str(d["is_simulated"])
                d["login_ok"] = str(d["login_ok"])
                d["clock_status"] = d.get("clock_status") or "unknown"
                out.append(d)
            return out
