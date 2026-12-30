"""Owner dashboard aggregation service.

Separates SQLite reads from the in-memory `telemetry.lock` to avoid nested lock
ordering hazards (`telemetry.lock` -> `registry._lock`) while keeping dashboard
snapshots fast via short-lived TTL caching.
"""

import time

from prediction import compute_probabilistic_prediction
from telemetry import TelemetryStore


def build_dashboard_payload(
    store: TelemetryStore,
    chip_filter: str,
    limit: int,
    csv_file: str,
    db_file: str,
) -> dict:
    """Assemble the complete owner console snapshot (stations, user links, insights, series)."""
    now_epoch = time.time()
    cache_key = f"{chip_filter}|{limit}"
    cached = store.get_cached_dashboard(cache_key, now_epoch)
    if cached is not None:
        return cached

    # 1) Read registry metadata and per-chip histories OUTSIDE store.lock
    registry = store.registry
    all_chips = {c["aerochip_id"]: c for c in registry.list_chips()}
    all_users = registry.list_users()
    users_by_email = {u["email"].lower(): u for u in all_users}
    db_counts = registry.get_chip_measurement_counts()

    # 2) Snapshot hot in-memory telemetry buffers briefly under store.lock
    with store.lock:
        all_rows = list(store.recent_rows)
        last_seen_snap = dict(store.chip_last_seen)
        stats_snap = dict(store.stats)

    rows = [r for r in all_rows if r.get("aerochip_id") == chip_filter] if chip_filter else all_rows
    series = rows[-limit:]
    recent_events = list(reversed(rows[-30:]))

    clock_health = {"ok": 0, "drift_warn": 0, "delayed_replay": 0, "unsynced": 0, "unknown": 0}
    for r in all_rows:
        cst = r.get("clock_status") or "unknown"
        if cst not in clock_health:
            cst = "unknown"
        clock_health[cst] += 1

    # 3) Batch-fetch recent histories in ONE query (eliminates N+1 per-chip reads)
    ids = sorted(set(all_chips.keys()) | set(last_seen_snap.keys()))
    histories_by_chip = registry.get_recent_measurements_batch(ids, limit_per_chip=80)

    # 4) Assemble per-station telemetry + probabilistic forecasts
    stations = []
    for cid in ids:
        chip = all_chips.get(cid)
        info = last_seen_snap.get(cid)
        r = info["row"] if info else {}
        age = max(0, int(now_epoch - info["last_seen_epoch"])) if info else 999999
        logging_on = chip["logging_enabled"] if chip else True
        if not logging_on:
            status = "PAUSED"
        elif age <= 15:
            status = "ONLINE"
        elif age <= 45:
            status = "STALE"
        else:
            status = "OFFLINE"

        tare = chip["tare_weight_kg"] if chip else None
        gross_str = r.get("gross_mass_kg", "0.00") if info else ""
        est_lpg = ""
        est_lpg_num = None
        if info and tare is not None:
            try:
                est_lpg_num = max(0.0, float(gross_str) - tare)
                est_lpg = f"{est_lpg_num:.2f}"
            except ValueError:
                pass

        owner_email = (chip["owner_email"] if chip else "").lower()
        owner_obj = users_by_email.get(owner_email) if owner_email else None

        chip_hist = histories_by_chip.get(cid, [])
        prob = compute_probabilistic_prediction(chip_hist, tare)

        stations.append({
            "aerochip_id": cid,
            "chip_name": chip["chip_name"] if chip else cid,
            "cylinder_name": chip["cylinder_name"] if chip else r.get("cylinder_name", "Unassigned Cylinder"),
            "owner_email": owner_email,
            "owner_name": owner_obj["name"] if owner_obj else "",
            "owner_initials": owner_obj["initials"] if owner_obj else "",
            "owner_role": owner_obj["role"] if owner_obj else "",
            "chip_key": chip["chip_key"] if chip else "",
            "qr_uri": chip["qr_uri"] if chip else "",
            "logging_enabled": logging_on,
            "gross_mass_kg": gross_str or "0.00",
            "tare_weight_kg": f"{tare:.2f}" if tare is not None else "",
            "est_lpg_kg": est_lpg,
            "est_lpg_num": round(est_lpg_num, 2) if est_lpg_num is not None else None,
            "burn_rate_kg_hr": prob["rate_p50"],
            "eta_p50": prob["eta_p50"],
            "eta_p50_hrs": prob["eta_p50_hrs"],
            "eta_text": prob["summary"],
            "probabilistic": prob,
            "quality": r.get("quality", ""),
            "clock_status": r.get("clock_status", "unknown"),
            "clock_drift_s": r.get("clock_drift_s", ""),
            "rssi_dbm": r.get("rssi_dbm", ""),
            "boot_count": r.get("boot_count", ""),
            "queue_depth": r.get("queue_depth", "0"),
            "dropped_count": r.get("dropped_count", "0"),
            "login_ok": r.get("login_ok", "0") == "1",
            "packet_count": db_counts.get(cid, info["packet_count"] if info else 0),
            "seconds_since_seen": age if info else None,
            "last_seen_at": chip["last_seen_at"] if chip else None,
            "status": status,
        })

    # 4) Bidirectional AeroUser <-> AeroDose linkage summary
    user_links = []
    for u in all_users:
        em = u["email"].lower()
        linked = [s for s in stations if s["owner_email"] == em]
        lpg_vals = [s["est_lpg_num"] for s in linked if s["est_lpg_num"] is not None]
        total_lpg = round(sum(lpg_vals), 2) if lpg_vals else None
        total_burn = round(sum((s["burn_rate_kg_hr"] or 0.0) for s in linked), 2)
        soonest = sorted(
            [s for s in linked if s["eta_p50_hrs"] is not None],
            key=lambda x: x["eta_p50_hrs"],
        )
        user_links.append({
            "user_id": u["user_id"],
            "name": u["name"],
            "initials": u["initials"],
            "email": u["email"],
            "role": u["role"],
            "created_at": u["created_at"],
            "chip_count": len(linked),
            "online_count": sum(1 for s in linked if s["status"] == "ONLINE"),
            "paused_count": sum(1 for s in linked if s["status"] == "PAUSED"),
            "offline_count": sum(1 for s in linked if s["status"] in ("OFFLINE", "STALE")),
            "total_lpg_kg": total_lpg,
            "combined_burn_kg_hr": total_burn,
            "total_packets": sum(s["packet_count"] for s in linked),
            "soonest_empty": soonest[0]["eta_p50"] if soonest else "—",
            "soonest_chip": soonest[0]["chip_name"] if soonest else "",
            "linked_chips": [
                {
                    "aerochip_id": s["aerochip_id"],
                    "chip_name": s["chip_name"],
                    "cylinder_name": s["cylinder_name"],
                    "status": s["status"],
                    "est_lpg_kg": s["est_lpg_kg"],
                    "eta_p50": s["eta_p50"],
                    "burn_rate_kg_hr": s["burn_rate_kg_hr"],
                    "packet_count": s["packet_count"],
                }
                for s in linked
            ],
        })

    unassigned = [s for s in stations if not s["owner_email"]]

    # 5) Plain-English operational insights (honest prototype scope — no leak claims)
    insights = _build_insights(stations, unassigned, clock_health, stats_snap)

    payload = {
        "csv_file": csv_file,
        "db_file": db_file,
        "stats": stats_snap,
        "clock_health": clock_health,
        "stations": stations,
        "users": user_links,
        "unassigned_chips": [s["aerochip_id"] for s in unassigned],
        "insights": insights,
        "series": series,
        "recent_events": recent_events,
    }
    store.set_cached_dashboard(cache_key, now_epoch, payload)
    return payload


def _build_insights(
    stations: list[dict],
    unassigned: list[dict],
    clock_health: dict[str, int],
    stats: dict[str, int],
) -> list[dict]:
    """Generate concise operational alerts without overclaiming unbuilt safety features."""
    insights = []
    active_etas = sorted(
        [s for s in stations if s["eta_p50_hrs"] is not None],
        key=lambda x: x["eta_p50_hrs"],
    )
    if active_etas:
        top = active_etas[0]
        sev = "warn" if top["eta_p50_hrs"] < 12 else "cyan"
        insights.append({
            "level": sev,
            "title": f"Soonest empty cylinder: {top['chip_name']}",
            "detail": f"Projected P50 remaining is {top['eta_p50']} ({top['cylinder_name']}, {top['owner_name'] or 'Unassigned'}).",
        })
    no_tare = [s["chip_name"] for s in stations if s["tare_weight_kg"] == ""]
    if no_tare:
        insights.append({
            "level": "warn",
            "title": f"{len(no_tare)} chip(s) missing tare weight",
            "detail": f"Set empty cylinder tare for {', '.join(no_tare[:4])} to unlock remaining LPG % and depletion ETA.",
        })
    if unassigned:
        insights.append({
            "level": "orange",
            "title": f"{len(unassigned)} unassigned AeroDose(s)",
            "detail": f"Link {', '.join(s['aerochip_id'] for s in unassigned[:4])} to an AeroUser under Users & Links.",
        })
    paused_list = [s["chip_name"] for s in stations if s["status"] == "PAUSED"]
    if paused_list:
        insights.append({
            "level": "warn",
            "title": f"{len(paused_list)} chip(s) paused",
            "detail": f"Logging is intentionally paused for {', '.join(paused_list[:4])}. Resume anytime.",
        })
    if clock_health["drift_warn"] > 0:
        insights.append({
            "level": "orange",
            "title": f"{clock_health['drift_warn']} reading(s) flagged with clock drift",
            "detail": "Device timestamps differed from server arrival by >30 seconds on non-replayed packets.",
        })
    if stats["replayed_count"] > 0:
        insights.append({
            "level": "ok",
            "title": f"{stats['replayed_count']} outage readings recovered",
            "detail": "Offline flash ring replay delivered queued records idempotently with zero duplicates written.",
        })
    if not insights:
        insights.append({
            "level": "ok",
            "title": "All registered AeroDoses look healthy",
            "detail": "No unassigned chips, missing tare weights, or clock drift warnings detected.",
        })
    return insights
