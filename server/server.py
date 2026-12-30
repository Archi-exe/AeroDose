"""AeroDose Telemetry & Portal Server (Flask).

Modular architecture:
  - `config.py`            -> environment variables, paths, constants, structured logging
  - `registry.py`          -> SQLite user/AeroChip/measurement persistence (WAL mode)
  - `prediction.py`        -> pure adaptive-timeframe OLS probabilistic depletion engine
  - `auth.py`              -> HMAC-SHA256 session cookies, RBAC guards, Android detection
  - `telemetry.py`         -> thread-safe ingest, deduplication, CSV append, TTL cache
  - `dashboard_service.py` -> owner console aggregation (lock-safe) & operational insights

Entry point:
  python3 server/server.py
  # or via WSGI (e.g. gunicorn -w 2 -b 0.0.0.0:5000 "server:app")
"""

import gzip
import hashlib
import hmac
import os
import time

from flask import Flask, jsonify, make_response, redirect, request, send_file, send_from_directory

import auth
import config
from dashboard_service import build_dashboard_payload
from matter_bridge import build_matter_state, get_matter_token
from ml_forecast import MLForecastManager
from prediction import compute_probabilistic_prediction  # re-exported for callers/tests
from registry import Registry
from telemetry import TelemetryStore

logger = config.configure_logging()

# Shared default singletons (re-exported for scripts & test suites importing `server`)
REGISTRY = Registry(config.DB_FILE)
STORE = TelemetryStore(REGISTRY, config.CSV_FILE)

# Backwards-compatible module-level aliases
CSV_FILE = config.CSV_FILE
DB_FILE = config.DB_FILE
SESSION_SECRET = config.SESSION_SECRET
SESSION_COOKIE = config.SESSION_COOKIE
STATS = STORE.stats
CSV_LOCK = STORE.lock
SEEN_KEYS = STORE.seen_keys
RECENT_ROWS = STORE.recent_rows
CHIP_LAST_SEEN = STORE.chip_last_seen
sign_session = auth.sign_session
read_session = auth.read_session
invalidate_dash_cache = STORE.invalidate_dash_cache
init_state = STORE.init_state


def _log_security_notices() -> None:
    """Emit startup warnings when running with local-demo security defaults."""
    if config.SESSION_SECRET_IS_EPHEMERAL:
        logger.warning(
            "AERODOSE_SESSION_SECRET not set — using ephemeral random secret "
            "(sessions reset on restart; set it for multi-worker deployments)."
        )
    if config.ALLOW_DEMO_RESET:
        logger.info(
            "Local demo password-reset mode is enabled (AERODOSE_ALLOW_DEMO_RESET=1). "
            "Set AERODOSE_ALLOW_DEMO_RESET=0 when SMTP delivery is configured."
        )


def _register_response_hooks(app: Flask) -> None:
    """Apply HTTP cache policies, JSON ETag/304 negotiation, and stdlib gzip compression."""
    etag_paths = (
        "/api/v1/dashboard",
        "/api/v1/portal/data",
        "/api/v1/calendar/days",
        "/api/v1/settings/font-theme",
    )

    @app.after_request
    def optimize_http_response(resp):
        path = request.path or ""
        if resp.status_code == 200:
            if path.startswith("/brand/"):
                resp.headers["Cache-Control"] = "public, max-age=604800, immutable"
            elif path.startswith("/static/"):
                resp.headers["Cache-Control"] = "public, max-age=604800, stale-while-revalidate=86400"
            elif path.startswith("/api/"):
                resp.headers.setdefault("Cache-Control", "no-store")
            elif (resp.mimetype or "").lower() == "text/html":
                # NEVER cache role-routed HTML pages — caching `/` serves stale portal.html
                # after owner login and causes an infinite redirect loop!
                resp.headers["Cache-Control"] = "private, no-store, max-age=0, must-revalidate"
                resp.headers["Pragma"] = "no-cache"
                resp.headers.pop("Expires", None)
            else:
                resp.headers.setdefault("Cache-Control", "private, max-age=0, must-revalidate")

            mime = (resp.mimetype or "").lower()
            # Lightweight ETag / 304 support for polled JSON endpoints
            if request.method == "GET" and path in etag_paths and mime == "application/json":
                resp.direct_passthrough = False
                raw_json = resp.get_data()
                etag = f'"{hashlib.blake2b(raw_json, digest_size=8).hexdigest()}"'
                resp.headers["ETag"] = etag
                resp.headers["Cache-Control"] = "private, no-cache"
                if request.headers.get("If-None-Match") == etag:
                    not_mod = make_response("", 304)
                    not_mod.headers["ETag"] = etag
                    not_mod.headers["Cache-Control"] = "private, no-cache"
                    not_mod.headers["X-Content-Type-Options"] = "nosniff"
                    return not_mod

            accept = request.headers.get("Accept-Encoding", "")
            if (
                "gzip" in accept
                and mime in config.COMPRESSIBLE_TYPES
                and "Content-Encoding" not in resp.headers
            ):
                resp.direct_passthrough = False
                raw = resp.get_data()
                if len(raw) >= 512:
                    comp = gzip.compress(raw, compresslevel=5)
                    resp.set_data(comp)
                    resp.headers["Content-Encoding"] = "gzip"
                    resp.headers["Content-Length"] = str(len(comp))
                    vary = resp.headers.get("Vary", "")
                    if "Accept-Encoding" not in vary:
                        resp.headers["Vary"] = f"{vary}, Accept-Encoding".strip(", ")

        # Baseline defensive headers suitable for both local dev and proxied hosting
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        return resp


def _parse_tz_offset(raw: str | None, default: int = 330) -> int:
    """Clamp requested timezone offset in minutes to valid UTC range [-12:00, +14:00]."""
    try:
        return max(-720, min(840, int(raw or default)))
    except ValueError:
        return default


def _authorized_calendar_chip_ids(
    registry: Registry, sess: dict, chip_id: str
) -> tuple[list[str] | None, tuple | None]:
    """Resolve chip ID scope for calendar endpoints, enforcing ownership boundaries."""
    if sess.get("role") == "owner":
        return ([chip_id] if chip_id else None), None
    allowed = [c["aerochip_id"] for c in auth.portal_authorized_chips(registry, sess)]
    if chip_id:
        if chip_id not in allowed:
            return None, (jsonify({"error": "Not authorized for this AeroChip"}), 403)
        return [chip_id], None
    return allowed, None


def _register_telemetry_routes(app: Flask, registry: Registry, store: TelemetryStore) -> None:
    """Register device ingestion, heartbeat, and legacy compatibility endpoints."""

    @app.route("/api/v1/ping", methods=["GET"])
    def chip_ping():
        """Lightweight two-way heartbeat for paused AeroChips to check if logging resumed."""
        cid = request.args.get("aerochip_id", "").strip()
        if not cid:
            return jsonify({"error": "aerochip_id required"}), 400
        chip, login_ok = registry.ensure_chip_online(cid, request.headers.get("X-AeroChip-Key"))
        return jsonify({
            "status": "ok" if chip["logging_enabled"] else "paused",
            "aerochip_id": chip["aerochip_id"],
            "cylinder_name": chip["cylinder_name"],
            "logging_enabled": chip["logging_enabled"],
            "login_ok": login_ok,
            "server_unix_ts": int(time.time()),
        }), 200

    @app.route("/data", methods=["POST"])
    def receive_legacy():
        """Backwards-compatible v0 single-reading ingest endpoint."""
        payload = request.get_json(silent=True) or {}
        cid = str(payload.get("aerochip_id") or payload.get("station_id") or "legacy-chip").strip()
        res, code = store.ingest_records([payload], cid, auth.extract_chip_key(payload))
        if res["errors"]:
            return jsonify({"status": "error", "details": res["errors"]}), 400
        return jsonify(res), code

    @app.route("/api/v1/measurements", methods=["POST"])
    def receive_single():
        """Primary single-reading telemetry ingest endpoint."""
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"status": "error", "error": "JSON object expected"}), 400
        cid = str(
            payload.get("aerochip_id")
            or payload.get("device_id")
            or payload.get("station_id")
            or "unknown-chip"
        ).strip()
        res, code = store.ingest_records([payload], cid, auth.extract_chip_key(payload))
        if res["errors"]:
            return jsonify({"status": "error", "details": res["errors"]}), 400
        logger.info(
            "LIVE %s | %s | login_ok=%s | %s kg | %s | saved=%d",
            cid, res["status"], res.get("login_ok"),
            payload.get("gross_mass_kg"), payload.get("quality"), res["saved"],
        )
        return jsonify(res), code

    @app.route("/api/v1/measurements/batch", methods=["POST"])
    def receive_batch():
        """Idempotent batch replay endpoint used after Wi-Fi/BLE outages."""
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or not isinstance(payload.get("records"), list):
            return jsonify({"status": "error", "error": 'expected {"records": [...]}'}), 400
        records = payload["records"]
        cid = str(
            payload.get("aerochip_id")
            or payload.get("device_id")
            or payload.get("station_id")
            or "unknown-chip"
        ).strip()
        res, code = store.ingest_records(records, cid, auth.extract_chip_key(payload))
        logger.info(
            "BATCH %s | %s | sent=%d | saved=%d dup=%d",
            cid, res["status"], len(records), res["saved"], res["duplicates"],
        )
        return jsonify(res), code


def _register_page_routes(app: Flask, registry: Registry, store: TelemetryStore) -> None:
    """Register HTML portal pages, PWA assets, brand media, and virtual kitchen setup/reset."""

    @app.route("/", methods=["GET"])
    def root_page():
        # Explicit view overrides (?mobile=1 or ?desktop=1) let users switch manually
        if request.args.get("mobile") == "1":
            resp = make_response(redirect("/app"))
            resp.delete_cookie("ad_prefer_desktop")
            return resp
        if request.args.get("desktop") == "1":
            sess = auth.read_session()
            target = config.DASHBOARD_FILE if (sess and sess.get("role") == "owner") else config.PORTAL_FILE
            resp = make_response(send_file(target))
            resp.set_cookie("ad_prefer_desktop", "1", max_age=30 * 86400, samesite="Lax")
            return resp

        if auth.is_android_request() and request.cookies.get("ad_prefer_desktop") != "1":
            qs = request.query_string.decode("utf-8", errors="ignore")
            return redirect(f"/app?{qs}" if qs else "/app")

        sess = auth.read_session()
        if sess and sess.get("role") == "owner":
            return send_file(config.DASHBOARD_FILE)
        return send_file(config.PORTAL_FILE)

    @app.route("/registry", methods=["GET"])
    def registry_page():
        sess = auth.read_session()
        if not sess or sess.get("role") != "owner":
            return redirect("/")
        return send_file(config.REGISTRY_FILE)

    @app.route("/portal", methods=["GET"])
    def portal_page():
        return redirect("/")

    @app.route("/kitchen", methods=["GET"])
    def kitchen_page():
        return send_file(config.KITCHEN_FILE)

    @app.route("/app", methods=["GET"])
    def mobile_app_page():
        return send_file(config.MOBILE_APP_FILE)

    @app.route("/manifest.json", methods=["GET"])
    def pwa_manifest():
        return send_file(config.MANIFEST_FILE, mimetype="application/manifest+json")

    @app.route("/sw.js", methods=["GET"])
    def pwa_sw():
        resp = send_file(config.SW_FILE, mimetype="application/javascript")
        resp.headers["Service-Worker-Allowed"] = "/"
        resp.headers["Cache-Control"] = "no-cache"
        return resp

    @app.route("/brand/<path:filename>", methods=["GET"])
    def brand_asset(filename: str):
        return send_from_directory(
            config.BRAND_DIR, filename, conditional=True, max_age=config.STATIC_CACHE_MAX_AGE
        )

    @app.route("/api/v1/kitchen/setup", methods=["POST"])
    def kitchen_setup():
        """Ensure virtual kitchen demo stations exist with verified labels & tare weights."""
        presets = [
            ("tandoor-01", "Tandoor Station", "19kg Tandoor Cyl A", 19.0, "TANDOOR-01-SIM"),
            ("fryer-02", "Fryer Station", "19kg Fryer Cyl B", 19.0, "FRYER-02-SIM"),
            ("reserve-03", "Reserve Rack", "14.2kg Backup Cyl", 15.2, "RESERVE-03-SIM"),
        ]
        owner = "vk@aerodose.local"
        for cid, cname, cyl, tare, key in presets:
            existing = registry.get_chip(cid)
            if not existing:
                registry.create_chip(
                    aerochip_id=cid,
                    chip_name=cname,
                    chip_key=key,
                    owner_email=owner,
                    cylinder_name=cyl,
                    tare_weight_kg=tare,
                    logging_enabled=True,
                )
            else:
                registry.update_chip(cid, {
                    "chip_name": cname,
                    "cylinder_name": cyl,
                    "tare_weight_kg": tare,
                    "owner_email": owner,
                })
        return jsonify({"ok": True, "stations": [p[0] for p in presets]}), 200

    @app.route("/api/v1/kitchen/reset", methods=["POST"])
    def kitchen_reset():
        """Delete ONLY virtual kitchen telemetry (tandoor-01, fryer-02, reserve-03) and rebuild cache."""
        import csv as _csv
        vk_ids = ("tandoor-01", "fryer-02", "reserve-03")
        placeholders = ",".join("?" for _ in vk_ids)

        with registry._lock, registry._connect() as conn:
            cur = conn.execute(f"DELETE FROM measurements WHERE aerochip_id IN ({placeholders})", vk_ids)
            deleted_db = cur.rowcount
            conn.execute(f"UPDATE aerochips SET last_seen_at = NULL WHERE aerochip_id IN ({placeholders})", vk_ids)

        removed_csv = 0
        with store.lock:
            if os.path.exists(store.csv_file):
                with open(store.csv_file, "r", newline="", encoding="utf-8") as f:
                    reader = _csv.DictReader(f)
                    fields = reader.fieldnames or config.CSV_COLUMNS
                    kept = []
                    for row in reader:
                        if (row.get("aerochip_id") or "") in vk_ids:
                            removed_csv += 1
                        else:
                            kept.append(row)
                with open(store.csv_file, "w", newline="", encoding="utf-8") as f:
                    writer = _csv.DictWriter(f, fieldnames=fields)
                    writer.writeheader()
                    writer.writerows(kept)

            for cid in vk_ids:
                store.chip_last_seen.pop(cid, None)
            store.seen_keys.clear()
            store.recent_rows.clear()
            store.init_state()
            store.invalidate_dash_cache()

        logger.info("KITCHEN RESET: deleted %d DB rows, %d CSV rows", deleted_db, removed_csv)
        return jsonify({
            "ok": True,
            "stations_reset": list(vk_ids),
            "deleted_db_rows": deleted_db,
            "deleted_csv_rows": removed_csv,
        }), 200


def _register_portal_routes(app: Flask, registry: Registry, store: TelemetryStore) -> None:
    """Register customer/shared login, password reset, device pairing, and portal data routes."""

    @app.route("/api/v1/portal/login", methods=["POST"])
    def portal_login():
        p = request.get_json(silent=True) or {}
        mode = p.get("mode", "auto")
        sess = None
        display = {}

        # Option A: User initials / name / email + password (owner or customer)
        if mode in ("user", "auto") and (p.get("identifier") or p.get("email") or p.get("initials")):
            ident = p.get("identifier") or p.get("email") or p.get("initials") or ""
            user = registry.verify_user_login(ident, p.get("password", ""))
            if user:
                role = user.get("role", "customer")
                sess = {
                    "mode": "user",
                    "role": role,
                    "email": user["email"],
                    "name": user["name"],
                    "initials": user["initials"],
                }
                display = dict(sess)

        # Option B: Direct AeroChip ID + Key (customer QR / chip login)
        if sess is None and mode in ("chip", "auto") and p.get("aerochip_id") and p.get("chip_key"):
            chip = registry.verify_chip_login(p.get("aerochip_id", ""), p.get("chip_key", ""))
            if chip:
                sess = {"mode": "chip", "role": "chip", "aerochip_id": chip["aerochip_id"]}
                display = {
                    "mode": "chip",
                    "role": "chip",
                    "aerochip_id": chip["aerochip_id"],
                    "name": chip["chip_name"],
                }

        if not sess:
            return jsonify({
                "ok": False,
                "error": "Invalid credentials. Check your initials/password or QR link.",
            }), 401

        resp = make_response(jsonify({"ok": True, "role": sess["role"], "session": display}), 200)
        auth.set_session_cookie(resp, sess)
        return resp

    @app.route("/api/v1/portal/logout", methods=["POST"])
    def portal_logout():
        resp = make_response(jsonify({"ok": True}), 200)
        auth.clear_session_cookie(resp)
        return resp

    @app.route("/api/v1/portal/data", methods=["GET"])
    def portal_data():
        sess = auth.read_session()
        if not sess:
            return jsonify({"authenticated": False}), 401

        chips = auth.portal_authorized_chips(registry, sess)
        removed_chips = (
            registry.list_removed_chips_for_owner(sess.get("email", ""))
            if sess.get("mode") == "user"
            else []
        )
        now_epoch = time.time()
        with store.lock:
            last_seen_snap = dict(store.chip_last_seen)

        chip_ids = [c["aerochip_id"] for c in chips]
        histories_by_chip = registry.get_recent_measurements_batch(chip_ids, limit_per_chip=120)

        out_chips = []
        for c in chips:
            cid = c["aerochip_id"]
            rows = histories_by_chip.get(cid, [])
            info = last_seen_snap.get(cid)
            age = max(0, int(now_epoch - info["last_seen_epoch"])) if info else None

            if not c["logging_enabled"]:
                status = "PAUSED"
            elif age is not None and age <= 15:
                status = "ONLINE"
            elif age is not None and age <= 45:
                status = "STALE"
            else:
                status = "OFFLINE"

            latest_gross = float(rows[-1]["gross_mass_kg"]) if rows else None
            tare = c["tare_weight_kg"]
            est_lpg = (
                round(max(0.0, latest_gross - tare), 2)
                if (latest_gross is not None and tare is not None)
                else None
            )
            prob = compute_probabilistic_prediction(rows, tare)

            out_chips.append({
                "aerochip_id": cid,
                "chip_name": c["chip_name"],
                "cylinder_name": c["cylinder_name"],
                "tare_weight_kg": tare,
                "logging_enabled": c["logging_enabled"],
                "status": status,
                "seconds_since_seen": age,
                "latest_gross_kg": latest_gross,
                "est_lpg_kg": est_lpg,
                "burn_rate_kg_hr": prob["rate_p50"],
                "eta_text": prob["summary"],
                "probabilistic": prob,
                "history": rows,
            })

        return jsonify({
            "authenticated": True,
            "session": sess,
            "chips": out_chips,
            "removed_chips": removed_chips,
        }), 200

    @app.route("/api/v1/portal/chips/add", methods=["POST"])
    def portal_add_chip():
        sess = auth.read_session()
        if not sess or sess.get("mode") != "user":
            return jsonify({"error": "User account login required to add AeroDoses"}), 401
        p = request.get_json(silent=True) or {}
        chip = registry.verify_chip_login(p.get("aerochip_id", ""), p.get("chip_key", ""))
        if not chip:
            return jsonify({"error": "Invalid AeroChip ID or Key"}), 401
        updated = registry.update_chip(chip["aerochip_id"], {
            "owner_email": sess["email"],
            "chip_name": p.get("chip_name") or chip["chip_name"],
            "removed_at": None,
            "undo_until": None,
            "previous_owner_email": "",
        })
        store.invalidate_dash_cache()
        return jsonify({"ok": True, "chip": updated}), 200

    @app.route("/api/v1/portal/chips/<aerochip_id>/remove", methods=["POST"])
    def portal_remove_chip(aerochip_id: str):
        sess = auth.read_session()
        if not sess or sess.get("mode") != "user":
            return jsonify({"error": "User account login required"}), 401
        try:
            res = registry.soft_remove_chip_from_owner(aerochip_id, sess["email"], undo_days=7)
            store.invalidate_dash_cache()
            return jsonify({"ok": True, "removed": res}), 200
        except ValueError as e:
            return jsonify({"error": str(e)}), 400

    @app.route("/api/v1/portal/chips/<aerochip_id>/undo-remove", methods=["POST"])
    def portal_undo_remove(aerochip_id: str):
        sess = auth.read_session()
        if not sess or sess.get("mode") != "user":
            return jsonify({"error": "User account login required"}), 401
        try:
            res = registry.undo_remove_chip(aerochip_id, sess["email"])
            store.invalidate_dash_cache()
            return jsonify({"ok": True, "restored": res}), 200
        except ValueError as e:
            return jsonify({"error": str(e)}), 400

    @app.route("/api/v1/portal/change-password", methods=["POST"])
    def portal_change_password():
        sess = auth.read_session()
        if not sess or sess.get("mode") != "user":
            return jsonify({"error": "User account login required"}), 401
        p = request.get_json(silent=True) or {}
        try:
            registry.change_user_password(
                sess["email"],
                p.get("current_password", ""),
                p.get("new_password", ""),
            )
            return jsonify({"ok": True}), 200
        except ValueError as e:
            return jsonify({"error": str(e)}), 400

    @app.route("/api/v1/portal/forgot-password", methods=["POST"])
    def portal_forgot_password():
        p = request.get_json(silent=True) or {}
        ident = str(p.get("identifier") or p.get("email") or p.get("initials") or "").strip()
        if not ident:
            return jsonify({"ok": False, "error": "Enter your initials, name, or email address."}), 400
        try:
            reset = registry.create_password_reset(ident, ttl_minutes=15)
            local, _, domain = reset["email"].partition("@")
            masked = f"{local[:1]}{'*' * max(1, min(4, len(local) - 1))}@{domain}" if domain else reset["email"]
            if config.ALLOW_DEMO_RESET:
                logger.info(
                    "AUTH reset code generated for %s (%s): %s (expires %s)",
                    reset["email"], reset["initials"], reset["code"], reset["expires_at"],
                )
                return jsonify({
                    "ok": True,
                    "delivery": "local_demo",
                    "masked_email": masked,
                    "initials": reset["initials"],
                    "expires_at": reset["expires_at"],
                    "ttl_minutes": reset["ttl_minutes"],
                    "demo_code": reset["code"],
                    "note": "Local demo mode (no SMTP server attached): use the 6-digit code shown below.",
                }), 200

            # Production path: deliver reset['code'] via SMTP/email provider without exposing it
            logger.info("AUTH reset code requested for %s (%s); SMTP delivery required", reset["email"], reset["initials"])
            return jsonify({
                "ok": True,
                "delivery": "email",
                "masked_email": masked,
                "initials": reset["initials"],
                "expires_at": reset["expires_at"],
                "ttl_minutes": reset["ttl_minutes"],
            }), 200
        except ValueError as e:
            return jsonify({"ok": False, "error": str(e)}), 404

    @app.route("/api/v1/portal/reset-password", methods=["POST"])
    def portal_reset_password():
        p = request.get_json(silent=True) or {}
        ident = str(p.get("identifier") or p.get("email") or p.get("initials") or "").strip()
        code = str(p.get("code") or "").strip()
        new_pw = str(p.get("new_password") or "")
        try:
            user = registry.reset_password_with_code(ident, code, new_pw)
            logger.info("AUTH password reset completed for %s (%s)", user["email"], user["initials"])
            return jsonify({"ok": True, "user": user}), 200
        except ValueError as e:
            return jsonify({"ok": False, "error": str(e)}), 400

    @app.route("/api/v1/portal/chips/<aerochip_id>/toggle-logging", methods=["POST"])
    def portal_toggle_logging(aerochip_id: str):
        sess = auth.read_session()
        if not sess:
            return jsonify({"error": "Not logged in"}), 401
        allowed = {c["aerochip_id"]: c for c in auth.portal_authorized_chips(registry, sess)}
        if aerochip_id not in allowed:
            return jsonify({"error": "Not authorized for this AeroChip"}), 403
        chip = allowed[aerochip_id]
        updated = registry.update_chip(aerochip_id, {"logging_enabled": not chip["logging_enabled"]})
        store.invalidate_dash_cache()
        return jsonify({"aerochip_id": aerochip_id, "logging_enabled": updated["logging_enabled"]}), 200

    @app.route("/api/v1/portal/chips/<aerochip_id>/swap-cylinder", methods=["POST"])
    def portal_swap_cylinder(aerochip_id: str):
        sess = auth.read_session()
        if not sess:
            return jsonify({"error": "Not logged in"}), 401
        allowed = {c["aerochip_id"]: c for c in auth.portal_authorized_chips(registry, sess)}
        if aerochip_id not in allowed:
            return jsonify({"error": "Not authorized for this AeroChip"}), 403
        p = request.get_json(silent=True) or {}
        try:
            updated = registry.update_chip(aerochip_id, {
                "cylinder_name": p.get("cylinder_name", "New Cylinder"),
                "tare_weight_kg": p.get("tare_weight_kg"),
            })
        except ValueError as e:
            return jsonify({"error": str(e)}), 400
        store.invalidate_dash_cache()
        return jsonify({
            "aerochip_id": aerochip_id,
            "cylinder_name": updated["cylinder_name"],
            "tare_weight_kg": updated["tare_weight_kg"],
        }), 200


def _register_owner_routes(app: Flask, registry: Registry, store: TelemetryStore) -> None:
    """Register owner-only registry CRUD, dashboard aggregation, settings, and CSV export."""

    @app.route("/api/v1/aerochips", methods=["GET"])
    def list_aerochips():
        err = auth.require_owner()
        if err:
            return err
        return jsonify({"aerochips": registry.list_chips()}), 200

    @app.route("/api/v1/aerochips", methods=["POST"])
    def create_aerochip():
        err = auth.require_owner()
        if err:
            return err
        p = request.get_json(silent=True) or {}
        try:
            tare = float(p["tare_weight_kg"]) if p.get("tare_weight_kg") not in (None, "") else None
            chip = registry.create_chip(
                aerochip_id=p.get("aerochip_id", ""),
                chip_name=p.get("chip_name", ""),
                chip_key=p.get("chip_key", ""),
                owner_email=p.get("owner_email", ""),
                cylinder_name=p.get("cylinder_name", "Unassigned Cylinder"),
                tare_weight_kg=tare,
                logging_enabled=bool(p.get("logging_enabled", True)),
            )
            store.invalidate_dash_cache()
            return jsonify(chip), 201
        except ValueError as e:
            return jsonify({"error": str(e)}), 400

    @app.route("/api/v1/aerochips/<aerochip_id>", methods=["PATCH"])
    def update_aerochip(aerochip_id: str):
        err = auth.require_owner()
        if err:
            return err
        p = request.get_json(silent=True) or {}
        try:
            updated = registry.update_chip(aerochip_id, p)
            store.invalidate_dash_cache()
            return jsonify(updated), 200
        except ValueError as e:
            return jsonify({"error": str(e)}), 400

    @app.route("/api/v1/aerochips/<aerochip_id>/toggle-logging", methods=["POST"])
    def toggle_logging(aerochip_id: str):
        err = auth.require_owner()
        if err:
            return err
        chip = registry.get_chip(aerochip_id)
        if not chip:
            return jsonify({"error": f"Unknown AeroChip '{aerochip_id}'"}), 404
        updated = registry.update_chip(aerochip_id, {"logging_enabled": not chip["logging_enabled"]})
        store.invalidate_dash_cache()
        logger.info("LOGGING %s -> %s", aerochip_id, "ON" if updated["logging_enabled"] else "PAUSED")
        return jsonify(updated), 200

    @app.route("/api/v1/aerochips/<aerochip_id>", methods=["DELETE"])
    def delete_aerochip(aerochip_id: str):
        err = auth.require_owner()
        if err:
            return err
        try:
            registry.delete_chip(aerochip_id)
            with store.lock:
                store.chip_last_seen.pop(aerochip_id, None)
            store.invalidate_dash_cache()
            return jsonify({"deleted": aerochip_id}), 200
        except ValueError as e:
            return jsonify({"error": str(e)}), 404

    @app.route("/api/v1/login", methods=["POST"])
    def chip_login():
        p = request.get_json(silent=True) or {}
        chip = registry.verify_chip_login(p.get("aerochip_id", ""), p.get("chip_key", ""))
        if not chip:
            return jsonify({"ok": False, "error": "Wrong aerochip_id or chip_key"}), 401
        return jsonify({"ok": True, "aerochip": chip}), 200

    @app.route("/api/v1/users", methods=["GET"])
    def list_users():
        err = auth.require_owner()
        if err:
            return err
        return jsonify({"users": registry.list_users()}), 200

    @app.route("/api/v1/users", methods=["POST"])
    def create_user():
        err = auth.require_owner()
        if err:
            return err
        p = request.get_json(silent=True) or {}
        try:
            user = registry.create_user(
                p.get("name", ""),
                p.get("email", ""),
                p.get("password", ""),
                p.get("initials", ""),
                p.get("role", "customer"),
            )
            return jsonify(user), 201
        except ValueError as e:
            return jsonify({"error": str(e)}), 400

    @app.route("/api/v1/dashboard", methods=["GET"])
    def dashboard_data():
        err = auth.require_owner()
        if err:
            return err
        chip_filter = request.args.get("aerochip_id", "").strip()
        try:
            limit = max(1, min(500, int(request.args.get("limit", "120"))))
        except ValueError:
            limit = 120
        payload = build_dashboard_payload(store, chip_filter, limit, store.csv_file, registry.db_path)
        return jsonify(payload), 200

    @app.route("/api/v1/settings/font-theme", methods=["GET"])
    def get_font_theme():
        val = registry.get_setting("font_theme", "editorial")
        if val not in config.ALLOWED_FONT_THEMES:
            val = "editorial"
        return jsonify({"font_theme": val}), 200

    @app.route("/api/v1/settings/font-theme", methods=["POST"])
    def set_font_theme():
        err = auth.require_owner()
        if err:
            return err
        p = request.get_json(silent=True) or {}
        val = str(p.get("font_theme", "")).strip().lower()
        if val not in config.ALLOWED_FONT_THEMES:
            return jsonify({"error": f"font_theme must be one of {', '.join(config.ALLOWED_FONT_THEMES)}"}), 400
        registry.set_setting("font_theme", val)
        return jsonify({"ok": True, "font_theme": val}), 200

    @app.route("/api/v1/calendar/days", methods=["GET"])
    def calendar_days():
        """Return per-date reading counts (GitHub/LeetCode-style heatmap) for authorized chips."""
        sess = auth.read_session()
        if not sess:
            return jsonify({"error": "Not logged in"}), 401
        chip_id = request.args.get("aerochip_id", "").strip()
        tz_offset = _parse_tz_offset(request.args.get("tz_offset"))
        ids, err = _authorized_calendar_chip_ids(registry, sess, chip_id)
        if err:
            return err
        return jsonify(registry.get_activity_calendar(ids, tz_offset_min=tz_offset)), 200

    @app.route("/api/v1/calendar/readings", methods=["GET"])
    def calendar_readings():
        """Return chronological readings strictly for a single YYYY-MM-DD date."""
        sess = auth.read_session()
        if not sess:
            return jsonify({"error": "Not logged in"}), 401
        date_str = request.args.get("date", "").strip()
        chip_id = request.args.get("aerochip_id", "").strip()
        tz_offset = _parse_tz_offset(request.args.get("tz_offset"))
        ids, err = _authorized_calendar_chip_ids(registry, sess, chip_id)
        if err:
            return err
        try:
            rows = registry.get_measurements_for_date(ids, date_str, tz_offset_min=tz_offset)
            return jsonify({
                "date": date_str,
                "aerochip_id": chip_id or "all",
                "count": len(rows),
                "readings": rows,
            }), 200
        except ValueError as e:
            return jsonify({"error": str(e)}), 400

    @app.route("/api/v1/status", methods=["GET"])
    def status():
        with store.lock:
            stats_snap = dict(store.stats)
        return jsonify({
            "service": "aerodose-flask-ingest",
            "csv_file": store.csv_file,
            "db_file": registry.db_path,
            **stats_snap,
        }), 200

    @app.route("/api/v1/csv", methods=["GET"])
    def download_csv():
        err = auth.require_owner()
        if err:
            return err
        if not os.path.exists(store.csv_file):
            return jsonify({"error": "CSV not created yet"}), 404
        return send_file(store.csv_file, mimetype="text/csv", as_attachment=True)

    def _require_owner_or_matter_token():
        """Allow either an authenticated owner session OR a valid X-Matter-Token header."""
        expected = get_matter_token()
        presented = (request.headers.get("X-Matter-Token") or "").strip()
        if expected and presented and hmac.compare_digest(presented, expected):
            return None
        return auth.require_owner()

    @app.route("/api/v1/matter/state", methods=["GET"])
    def matter_state():
        """Expose AeroChips mapped to Matter 1.4/1.5 bridged endpoints & vendor cluster 0xFFF1FC01."""
        err = _require_owner_or_matter_token()
        if err:
            return err
        return jsonify(build_matter_state(store, store.csv_file, registry.db_path)), 200

    @app.route("/api/v1/matter/endpoints/<aerochip_id>/logging", methods=["POST"])
    def matter_set_logging(aerochip_id: str):
        """Handle two-way Matter OnOff (0x0006) toggles mapped strictly to logging_enabled."""
        err = _require_owner_or_matter_token()
        if err:
            return err
        chip = registry.get_chip(aerochip_id)
        if not chip:
            return jsonify({"error": f"Unknown AeroChip '{aerochip_id}'"}), 404
        p = request.get_json(silent=True) or {}
        if "logging_enabled" not in p:
            return jsonify({"error": "logging_enabled boolean required"}), 400
        enabled = bool(p["logging_enabled"])
        updated = registry.update_chip(aerochip_id, {"logging_enabled": enabled})
        store.invalidate_dash_cache()
        logger.info("MATTER OnOff -> %s logging_enabled=%s", aerochip_id, enabled)
        return jsonify({
            "ok": True,
            "aerochip_id": aerochip_id,
            "logging_enabled": updated["logging_enabled"],
        }), 200


def _register_ml_routes(
    app: Flask, registry: Registry, store: TelemetryStore, ml_manager: MLForecastManager
) -> None:
    """Register ML-assisted consumption forecasting, status, and owner retrain endpoints."""

    @app.route("/api/v1/ml/status", methods=["GET"])
    def ml_status():
        sess = auth.read_session()
        if not sess:
            return jsonify({"error": "Not logged in"}), 401
        full = ml_manager.get_status()
        if sess.get("role") == "owner":
            return jsonify(full), 200
        allowed = {c["aerochip_id"] for c in auth.portal_authorized_chips(registry, sess)}
        filtered = {k: v for k, v in (full.get("chips") or {}).items() if k in allowed}
        return jsonify({**full, "chips": filtered}), 200

    @app.route("/api/v1/ml/predict", methods=["GET"])
    def ml_predict():
        sess = auth.read_session()
        if not sess:
            return jsonify({"error": "Not logged in"}), 401
        chip_id = request.args.get("aerochip_id", "").strip()
        if not chip_id:
            return jsonify({"error": "aerochip_id required"}), 400
        model_key = request.args.get("model", "ridge").strip().lower()
        horizon = request.args.get("horizon", "6h").strip().lower()

        if sess.get("role") != "owner":
            allowed = {c["aerochip_id"]: c for c in auth.portal_authorized_chips(registry, sess)}
            if chip_id not in allowed:
                return jsonify({"error": "Not authorized for this AeroChip"}), 403
            chip = allowed[chip_id]
        else:
            chip = registry.get_chip(chip_id)
            if not chip:
                return jsonify({"error": f"Unknown AeroChip '{chip_id}'"}), 404

        recent = registry.get_recent_measurements(chip_id, limit=1)
        latest_gross = float(recent[-1]["gross_mass_kg"]) if recent else None
        result = ml_manager.predict(
            aerochip_id=chip_id,
            model_key=model_key,
            horizon=horizon,
            latest_gross_kg=latest_gross,
            tare_weight_kg=chip["tare_weight_kg"],
        )
        return jsonify(result), 200

    @app.route("/api/v1/ml/train", methods=["POST"])
    def ml_train():
        err = auth.require_owner()
        if err:
            return err
        status = ml_manager.train_all(registry)
        code = 200 if status.get("available") else 503
        logger.info("ML retrain triggered -> available=%s chips=%d", status.get("available"), len(status.get("chips") or {}))
        return jsonify(status), code


def create_app(
    registry: Registry | None = None,
    store: TelemetryStore | None = None,
    ml_manager: MLForecastManager | None = None,
) -> Flask:
    """Application factory creating a configured AeroDose Flask app."""
    flask_app = Flask(__name__)
    # Do NOT set a global 7-day SEND_FILE_MAX_AGE_DEFAULT — send_file() on HTML
    # routes inherits it and breaks role-based routing (/ portal <-> dashboard).
    flask_app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0

    reg = registry if registry is not None else REGISTRY
    st = store if store is not None else STORE
    ml = ml_manager if ml_manager is not None else MLForecastManager(
        os.path.join(os.path.dirname(reg.db_path), "models", "aerodose_ml.pkl")
    )

    _register_response_hooks(flask_app)
    _register_telemetry_routes(flask_app, reg, st)
    _register_page_routes(flask_app, reg, st)
    _register_portal_routes(flask_app, reg, st)
    _register_owner_routes(flask_app, reg, st)
    _register_ml_routes(flask_app, reg, st, ml)
    return flask_app


# Initialize default runtime state and WSGI app object
STORE.init_state()
app = create_app(REGISTRY, STORE)

if __name__ == "__main__":
    _log_security_notices()
    logger.info("AeroDose server listening on http://%s:%d", config.HOST, config.PORT)
    logger.info("  Dashboard : http://127.0.0.1:%d/", config.PORT)
    logger.info("  Mobile App: http://127.0.0.1:%d/app", config.PORT)
    logger.info("  Registry  : http://127.0.0.1:%d/registry", config.PORT)
    logger.info("  Database  : %s", config.DB_FILE)
    logger.info("  ML CSV    : %s", config.CSV_FILE)
    app.run(host=config.HOST, port=config.PORT, debug=config.DEBUG)
