"""
AeroDose Virtual Restaurant Simulator (Python stdlib only — zero extra packages)

Simulates 3 virtual restaurant stations alongside your live Wokwi `meow00` chip:
  - tandoor-01 : 19 kg commercial cylinder (strong lunch/dinner peaks)
  - fryer-02   : 19 kg commercial cylinder (steady daytime burn + occasional vibration noise)
  - reserve-03 : 14.2 kg domestic backup cylinder (mostly idle)

Features:
  - Seeds realistic historical backfill (--backfill-hours, default 2h) on startup
    so the dashboard immediately displays a multi-hour consumption curve & burn-rate ETA.
  - Continues streaming live points every --interval seconds (default 5s).
  - Respects two-way `logging_enabled` from the server (pauses if user clicks Stop Logging).
  - Simulates automatic cylinder replacement (STEP_CHANGE) when a cylinder nears empty.
  - Clearly marks every packet `is_simulated: true` (honest dossier rule).

Usage:
  python3 /home/archy/Code-Projs/AeroDose/simulator/virtual_restaurant.py
  python3 /home/archy/Code-Projs/AeroDose/simulator/virtual_restaurant.py --backfill-hours 4 --interval 5
"""

import argparse
from datetime import datetime, timedelta, timezone
import json
import logging
import math
import os
import random
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

IST_TZ = timezone(timedelta(hours=5, minutes=30))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | sim | %(message)s",
    datefmt="%H:%M:%S",
    stream=sys.stdout,
)
logger = logging.getLogger("aerodose.sim")


class VirtualStation:
    def __init__(
        self,
        aerochip_id: str,
        chip_name: str,
        cylinder_name: str,
        tare_kg: float,
        initial_lpg_kg: float,
        rated_fill_kg: float,
        base_burn_kg_hr: float,
        peak_multiplier: float,
    ):
        self.aerochip_id = aerochip_id
        self.chip_name = chip_name
        self.cylinder_name = cylinder_name
        self.tare_kg = tare_kg
        self.lpg_kg = initial_lpg_kg
        self.rated_fill_kg = rated_fill_kg
        self.base_burn_kg_hr = base_burn_kg_hr
        self.peak_multiplier = peak_multiplier
        self.seq = 1
        self.logging_enabled = True

    def meal_factor(self, dt_ist: datetime) -> float:
        """Smooth meal-period demand curve in IST (breakfast ~9, lunch ~13, dinner ~20.5)."""
        h = dt_ist.hour + dt_ist.minute / 60.0
        breakfast = math.exp(-((h - 9.0) ** 2) / 2.5)
        lunch = 1.3 * math.exp(-((h - 13.2) ** 2) / 3.0)
        dinner = 1.6 * math.exp(-((h - 20.5) ** 2) / 3.5)
        return 0.25 + self.peak_multiplier * (breakfast + lunch + dinner)

    def step(self, dt_ist: datetime, dt_seconds: float, source: str = "live") -> dict:
        dt_hr = dt_seconds / 3600.0
        burn = self.base_burn_kg_hr * self.meal_factor(dt_ist) * dt_hr * random.uniform(0.85, 1.15)
        self.lpg_kg = max(0.0, self.lpg_kg - burn)

        quality = "OK_STABLE"
        spread = round(random.uniform(0.005, 0.03), 3)

        # Simulate cylinder swap when nearly empty
        if self.lpg_kg < 0.7:
            self.lpg_kg = self.rated_fill_kg
            quality = "STEP_CHANGE"
            spread = 0.02
        elif random.random() < 0.06:
            quality = "OK_NOISY"
            spread = round(random.uniform(0.26, 0.45), 3)

        noise = random.gauss(0.0, 0.015 if quality == "OK_STABLE" else 0.08)
        gross_kg = round(self.tare_kg + self.lpg_kg + noise, 2)

        pkt = {
            "schema_version": 3,
            "aerochip_id": self.aerochip_id,
            "cylinder_name": self.cylinder_name,
            "is_simulated": True,
            "seq": self.seq,
            "boot_count": 1,
            "measured_at": dt_ist.strftime("%Y-%m-%dT%H:%M:%S+05:30"),
            "time_synced": True,
            "unix_ts": int(dt_ist.timestamp()),
            "gross_mass_kg": gross_kg,
            "sample_spread_kg": spread,
            "quality": quality,
            "source": source,
            "transport": "virtual_sim",
            "rssi_dbm": random.randint(-72, -54),
            "queue_depth": 0,
            "dropped_count": 0,
        }
        self.seq += 1
        return pkt


def post_json(url: str, body: dict) -> dict | None:
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json", "ngrok-skip-browser-warning": "true"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError) as e:
        logger.warning("Server unreachable (%s) — retrying next tick", e)
        return None


def get_json(url: str) -> dict | None:
    req = urllib.request.Request(
        url,
        headers={"ngrok-skip-browser-warning": "true"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError) as e:
        logger.warning("Ping failed (%s)", e)
        return None


def seed_local_registry(db_path: str, stations: list[VirtualStation], owner_email: str) -> None:
    """If running alongside local aerodose.db, populate friendly names & tare weights."""
    if not os.path.exists(db_path):
        return
    now_iso = datetime.now(IST_TZ).strftime("%Y-%m-%dT%H:%M:%S+05:30")
    conn = sqlite3.connect(db_path, timeout=10)
    try:
        for st in stations:
            existing = conn.execute(
                "SELECT aerochip_id FROM aerochips WHERE aerochip_id = ?",
                (st.aerochip_id,),
            ).fetchone()
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO aerochips (
                        aerochip_id, chip_name, chip_key, owner_email,
                        cylinder_name, tare_weight_kg, logging_enabled, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 1, ?)
                    """,
                    (
                        st.aerochip_id,
                        st.chip_name,
                        f"{st.aerochip_id.upper()}-SIM",
                        owner_email,
                        st.cylinder_name,
                        st.tare_kg,
                        now_iso,
                    ),
                )
            else:
                conn.execute(
                    """
                    UPDATE aerochips
                    SET chip_name = ?, cylinder_name = ?, tare_weight_kg = ?
                    WHERE aerochip_id = ?
                    """,
                    (st.chip_name, st.cylinder_name, st.tare_kg, st.aerochip_id),
                )
        conn.commit()
        logger.info("Synced %d station labels & tare weights into %s", len(stations), db_path)
    finally:
        conn.close()


def build_stations() -> list[VirtualStation]:
    return [
        VirtualStation("tandoor-01", "Tandoor Station", "19kg Tandoor Cyl A", 19.0, 14.8, 19.0, 0.85, 1.25),
        VirtualStation("fryer-02", "Fryer Station", "19kg Fryer Cyl B", 19.0, 11.2, 19.0, 0.55, 0.90),
        VirtualStation("reserve-03", "Reserve Rack", "14.2kg Backup Cyl", 15.2, 14.0, 14.2, 0.04, 0.15),
    ]


def main() -> None:
    default_db = os.path.normpath(
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "aerodose.db")
    )
    parser = argparse.ArgumentParser(description="AeroDose Virtual Restaurant Simulator")
    parser.add_argument("--server", default="http://127.0.0.1:5000", help="AeroDose server base URL")
    parser.add_argument("--db", default=default_db, help="Local SQLite registry path (for friendly names/tares)")
    parser.add_argument("--owner", default="", help="Optional owner_email for newly seeded virtual stations")
    parser.add_argument("--no-seed-db", action="store_true", help="Skip updating local aerodose.db metadata")
    parser.add_argument("--interval", type=float, default=5.0, help="Live send interval in seconds")
    parser.add_argument("--backfill-hours", type=float, default=2.0, help="Hours of initial history to seed")
    parser.add_argument("--once", action="store_true", help="Send backfill + 1 live tick then exit")
    args = parser.parse_args()

    base = args.server.rstrip("/")
    stations = build_stations()
    logger.info("AeroDose Virtual Restaurant starting -> %s", base)

    if not args.no_seed_db:
        seed_local_registry(args.db, stations, args.owner.strip().lower())

    # 1) Seed realistic backfill points (every 5 minutes over --backfill-hours)
    if args.backfill_hours > 0:
        now_ist = datetime.now(IST_TZ)
        step_sec = 300
        steps = max(1, int((args.backfill_hours * 3600) / step_sec))
        start_ist = now_ist - timedelta(seconds=steps * step_sec)
        for st in stations:
            batch = []
            for i in range(steps):
                t = start_ist + timedelta(seconds=i * step_sec)
                batch.append(st.step(t, step_sec, source="live"))
            res = post_json(f"{base}/api/v1/measurements/batch", {"aerochip_id": st.aerochip_id, "records": batch})
            if res:
                st.logging_enabled = bool(res.get("logging_enabled", True))
                logger.info(
                    "BACKFILL %s: %d pts -> saved=%s dup=%s status=%s",
                    st.aerochip_id, len(batch), res.get("saved"), res.get("duplicates"), res.get("status"),
                )

    # 2) Live streaming loop
    try:
        while True:
            now_ist = datetime.now(IST_TZ)
            for st in stations:
                if not st.logging_enabled:
                    ping = get_json(f"{base}/api/v1/ping?aerochip_id={urllib.parse.quote(st.aerochip_id)}")
                    if ping:
                        st.logging_enabled = bool(ping.get("logging_enabled", True))
                        logger.info("%s -> %s", st.aerochip_id, "RESUMED" if st.logging_enabled else "PAUSED (ping)")
                    continue

                pkt = st.step(now_ist, args.interval, source="live")
                res = post_json(f"{base}/api/v1/measurements", pkt)
                if res:
                    st.logging_enabled = bool(res.get("logging_enabled", True))
                    status = "PAUSED" if not st.logging_enabled else f"{pkt['gross_mass_kg']:.2f} kg ({pkt['quality']})"
                    logger.info("%s #%d -> %s", st.aerochip_id, pkt["seq"], status)
            if args.once:
                break
            time.sleep(args.interval)
    except KeyboardInterrupt:
        logger.info("Virtual restaurant stopped.")


if __name__ == "__main__":
    main()
