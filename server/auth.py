"""Authentication, signed session cookies, and request authorization helpers.

Session tokens are HMAC-SHA256 signed JSON payloads stored in an `HttpOnly`,
`SameSite=Lax` cookie so no server-side session database is required.
"""

import base64
import hashlib
import hmac
import json

from flask import jsonify, request

import config
from registry import Registry


def sign_session(payload: dict) -> str:
    """Serialize and HMAC-SHA256 sign a session dictionary."""
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    b64 = base64.urlsafe_b64encode(raw).decode("ascii")
    sig = hmac.new(config.SESSION_SECRET, b64.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{b64}.{sig}"


def read_session() -> dict | None:
    """Verify and decode the current request's session cookie, or return `None`."""
    token = request.cookies.get(config.SESSION_COOKIE, "")
    if "." not in token:
        return None
    b64, sig = token.rsplit(".", 1)
    expected = hmac.new(config.SESSION_SECRET, b64.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        return json.loads(base64.urlsafe_b64decode(b64.encode("ascii")).decode("utf-8"))
    except Exception:
        return None


def set_session_cookie(resp, payload: dict) -> None:
    """Attach the signed session cookie to a Flask response."""
    resp.set_cookie(
        config.SESSION_COOKIE,
        sign_session(payload),
        httponly=True,
        samesite="Lax",
        secure=config.COOKIE_SECURE,
        max_age=config.SESSION_MAX_AGE_SECONDS,
    )


def clear_session_cookie(resp) -> None:
    """Clear the signed session cookie from a Flask response."""
    resp.delete_cookie(config.SESSION_COOKIE)


def require_owner():
    """Return a Flask error tuple `(response, status)` if caller is not an owner."""
    sess = read_session()
    if not sess:
        return jsonify({"error": "Not logged in"}), 401
    if sess.get("role") != "owner":
        return jsonify({"error": "Owner access required"}), 403
    return None


def portal_authorized_chips(registry: Registry, sess: dict) -> list[dict]:
    """Return the AeroChips visible to the given authenticated portal session."""
    if sess.get("mode") == "user":
        return registry.list_chips_for_owner(sess.get("email", ""))
    if sess.get("mode") == "chip":
        chip = registry.get_chip(sess.get("aerochip_id", ""))
        return [chip] if chip else []
    return []


def extract_chip_key(payload: dict) -> str | None:
    """Extract a device login key from HTTP headers or JSON payload."""
    return (
        request.headers.get("X-AeroChip-Key")
        or request.headers.get("X-Device-Token")
        or payload.get("chip_key")
        or None
    )


def is_android_request() -> bool:
    """Detect Android browsers via Chromium Client Hint or User-Agent."""
    platform = (request.headers.get("Sec-CH-UA-Platform") or "").lower()
    ua = (request.headers.get("User-Agent") or "").lower()
    return ("android" in platform) or ("android" in ua)
