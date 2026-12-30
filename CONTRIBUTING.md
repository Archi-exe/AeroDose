# Contributing to AeroDose

Thank you for contributing to **AeroDose**! Because AeroDose spans embedded ESP32 firmware, a Python/Flask backend, a virtual restaurant simulator, and web/mobile dashboards, please follow the conventions below so reviews stay fast and reliable.

## Development Setup

### Backend & Simulator (Python 3.11+)
```bash
# bash/zsh
python3 -m venv .venv && source .venv/bin/activate
pip install -r server/requirements.txt
python3 server/server.py
```
```fish
# fish (if using a pre-existing virtualenv such as molten)
/home/archy/.venvs/molten/bin/python server/server.py
```

Copy `.env.example` to set optional environment variables (never commit real secrets).

### Firmware (ESP32 / PlatformIO + Wokwi)
1. Copy `firmware/aerochip/include/secrets.example.h` → `firmware/aerochip/include/secrets.h` (gitignored).
2. Open `firmware/aerochip/` in VS Code with the PlatformIO IDE and Wokwi extensions.
3. Build with PlatformIO (`pio run`) and simulate via `F1 → Wokwi: Start Simulator`.

## Project Rules & Prototype Honesty

See [`GEMINI.md`](GEMINI.md) and [`docs/AeroDose_Project_Dossier.txt`](docs/AeroDose_Project_Dossier.txt):
- **Mandatory `CHANGELOG.md` update:** Every change (code, firmware, config, schema, or docs) must prepend a newest-first entry recording the date (`YYYY-MM-DD`), files changed, what changed, and **why**.
- **Never commit data or secrets:** `data/*.csv`, `data/*.db*`, and `firmware/aerochip/include/secrets.h` are gitignored. Double-check `git status` before pushing.
- **Keep `is_simulated` accurate:** Never disguise simulated readings as physical hardware measurements.
- **No unverified safety claims:** Do not claim gas-leak detection, valve shutoff, explosion-proof certification, or calibrated accuracy until real hardware testing supports it.
- **Never invent cylinder tare weights:** Leave `tare_weight_kg` blank/`null` when unknown instead of fabricating an LPG estimate.

## Coding Conventions

- **Python (`server/`, `simulator/`, `tests/`):**
  - Keep modules focused (configuration, persistence, prediction, auth, ingestion, routes).
  - Use the standard `logging` module rather than bare `print()` calls in server modules.
  - Write type hints and concise module/function docstrings explaining *why* (not just restating code).
- **C++ (`firmware/aerochip/`):**
  - Keep header declarations in `include/` and implementations in `src/`.
  - Never use C++ bitfields for wire/flash serialization — use explicit shifts, masks, and CRC checks (`storage_pack.cpp`).
- **Frontend (`server/static/`, `docs/`):**
  - Escape all untrusted/dynamic text before injecting into `innerHTML`.
  - Keep shared theme, tooltip, loading, and calendar helpers in `aerodose-theme.*` and `aerodose-calendar.js`.
  - Bump `?v=` cache-buster query parameters whenever modifying shared CSS or JS assets.

## Verification Checklist Before Opening a PR

Run these checks locally (CI runs the same checks automatically):

```bash
# Python syntax & unit tests
python3 -m py_compile server/*.py simulator/*.py
python3 -m unittest discover -s tests -v

# JavaScript syntax
node --check server/static/aerodose-theme.js
node --check server/static/aerodose-calendar.js
node --check server/static/sw.js
```

## Commit Messages & Pull Requests

- Use short, imperative commit subjects (e.g., `Fix regime-shift boundary in prediction window selector`).
- Keep PRs focused on a single feature or bug fix and complete the PR checklist template.
