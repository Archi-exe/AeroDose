# Security Policy

## Supported Scope

AeroDose is currently an **active engineering prototype** intended for local development, simulation, and controlled bench evaluation. It is **not** certified for unattended commercial deployment or safety-critical gas infrastructure.

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for suspected security vulnerabilities, leaked credentials, or authentication bypasses.

Instead, report privately:
1. Open a **GitHub Security Advisory** (Repository → **Security** → **Report a vulnerability**), or
2. Email the maintainer directly at **assassinofreapers@gmail.com** with `[AeroDose Security]` in the subject line.

Please include:
- A concise description of the issue and potential impact.
- Affected files, endpoints, or firmware modules.
- Steps to reproduce or a proof-of-concept request.

We aim to acknowledge reports within **72 hours** and share a remediation plan as soon as the issue is verified.

## Security Hygiene in This Prototype

- **Password hashing:** User passwords and 6-digit password reset codes are hashed with salted `scrypt` (`n=16384, r=8, p=1`) and verified with `hmac.compare_digest`.
- **Session cookies:** Signed with HMAC-SHA256 (`AERODOSE_SESSION_SECRET`), `HttpOnly`, and `SameSite=Lax`. Set `AERODOSE_COOKIE_SECURE=1` behind HTTPS.
- **Secrets management:** Local credentials (`secrets.h`), databases (`data/*.db*`), and CSV logs (`data/*.csv`) are excluded via `.gitignore`.
- **Production checklist (before any public hosting):**
  - Set a strong, persistent `AERODOSE_SESSION_SECRET`.
  - Set `AERODOSE_ALLOW_DEMO_RESET=0` and connect a real SMTP/email provider for password resets.
  - Set `AERODOSE_COOKIE_SECURE=1` and terminate TLS behind a reverse proxy (e.g., Nginx/Caddy).
  - Run with a production WSGI server (e.g., `gunicorn`), never Flask's built-in development server.
  - Replace `TLS_SKIP_VERIFY = true` in `firmware/aerochip/include/config.h` with pinned Root CA verification.
  - Add per-device cryptographic authentication and rate limiting before onboarding external hardware.
