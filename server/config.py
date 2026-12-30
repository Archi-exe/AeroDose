"""Centralized configuration, filesystem paths, and structured logging for AeroDose.

All runtime knobs are configurable via environment variables (see `.env.example`
at the repository root) with safe defaults for local prototyping.
"""

from datetime import timedelta, timezone
import logging
from logging.handlers import RotatingFileHandler
import os
import secrets
import sys

# ---------------------------------------------------------------------------
# Filesystem paths (resolved relative to this file so launch cwd never matters)
# ---------------------------------------------------------------------------
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.normpath(os.path.join(BASE_DIR, ".."))
STATIC_DIR = os.path.join(BASE_DIR, "static")
BRAND_DIR = os.path.normpath(os.path.join(REPO_ROOT, "docs", "brand"))

DASHBOARD_FILE = os.path.join(STATIC_DIR, "dashboard.html")
REGISTRY_FILE = os.path.join(STATIC_DIR, "registry.html")
PORTAL_FILE = os.path.join(STATIC_DIR, "portal.html")
MOBILE_APP_FILE = os.path.join(STATIC_DIR, "app.html")
MANIFEST_FILE = os.path.join(STATIC_DIR, "manifest.json")
SW_FILE = os.path.join(STATIC_DIR, "sw.js")
KITCHEN_FILE = os.path.join(STATIC_DIR, "kitchen.html")

CSV_FILE = os.path.abspath(
    os.environ.get(
        "AERODOSE_CSV",
        os.path.join(REPO_ROOT, "data", "aerodose_measurements.csv"),
    )
)
DB_FILE = os.path.abspath(
    os.environ.get(
        "AERODOSE_DB",
        os.path.join(REPO_ROOT, "data", "aerodose.db"),
    )
)

# ---------------------------------------------------------------------------
# Server & security settings
# ---------------------------------------------------------------------------
HOST = os.environ.get("AERODOSE_HOST", "0.0.0.0")
PORT = int(os.environ.get("PORT", "5000"))
DEBUG = os.environ.get("AERODOSE_DEBUG", "0") == "1"

_env_secret = os.environ.get("AERODOSE_SESSION_SECRET", "").strip()
SESSION_SECRET_IS_EPHEMERAL = not bool(_env_secret)
SESSION_SECRET: bytes = (_env_secret or secrets.token_hex(32)).encode("utf-8")
SESSION_COOKIE = "aerodose_session"
SESSION_MAX_AGE_SECONDS = 86400 * 7
COOKIE_SECURE = os.environ.get("AERODOSE_COOKIE_SECURE", "0") == "1"

# When "1" (default for local demos without SMTP), /forgot-password returns demo_code
# directly in JSON. Always set AERODOSE_ALLOW_DEMO_RESET=0 in public deployments.
ALLOW_DEMO_RESET = os.environ.get("AERODOSE_ALLOW_DEMO_RESET", "1") == "1"

# ---------------------------------------------------------------------------
# Domain, HTTP caching, and telemetry constants
# ---------------------------------------------------------------------------
IST_TZ = timezone(timedelta(hours=5, minutes=30))
DASH_CACHE_TTL = 1.5
STATIC_CACHE_MAX_AGE = 604800  # 7 days
RECENT_ROWS_MAXLEN = 500
CLOCK_DRIFT_WARN_SECONDS = 30
ALLOWED_FONT_THEMES = ("editorial", "newsroom", "studio", "atelier", "classic")

COMPRESSIBLE_TYPES = (
    "text/html",
    "text/css",
    "application/javascript",
    "text/javascript",
    "application/json",
    "image/svg+xml",
    "text/plain",
)

# Canonical ML-ready CSV export header order.
# Note: `received_at_utc` retains its legacy column name for compatibility with
# existing CSV/DB exports, while storing IST (+05:30) ISO-8601 timestamps.
CSV_COLUMNS = [
    "received_at_utc",
    "measured_at",
    "unix_ts",
    "time_synced",
    "aerochip_id",
    "cylinder_name",
    "gross_mass_kg",
    "tare_weight_kg",
    "est_lpg_kg",
    "sample_spread_kg",
    "quality",
    "source",
    "transport",
    "rssi_dbm",
    "seq",
    "boot_count",
    "queue_depth",
    "dropped_count",
    "is_simulated",
    "day_of_week",
    "hour_float",
    "login_ok",
    "clock_drift_s",
    "clock_status",
]


def configure_logging() -> logging.Logger:
    """Configure application-wide structured logging (stdout + optional rotating file)."""
    level_name = os.environ.get("AERODOSE_LOG_LEVEL", "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)

    logger = logging.getLogger("aerodose")
    logger.setLevel(level)
    if logger.handlers:
        return logger

    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(formatter)
    logger.addHandler(stream_handler)

    log_file = os.environ.get("AERODOSE_LOG_FILE", "").strip()
    if log_file:
        os.makedirs(os.path.dirname(os.path.abspath(log_file)), exist_ok=True)
        file_handler = RotatingFileHandler(
            log_file, maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8"
        )
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)

    logger.propagate = False
    return logger
