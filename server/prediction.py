"""Adaptive-timeframe probabilistic LPG depletion forecast engine.

Pure, zero-I/O module (no Flask or SQLite dependency) so forecasting logic can
be thoroughly unit-tested and reused across backend endpoints and future ML pipelines.

Core problem solved:
  - Too wide a lookback window mixes stale idle hours into a newly active burn,
    underestimating the current consumption rate.
  - Too narrow a lookback window overreacts to a few noisy points, overestimating
    consumption.

Algorithm:
  1. Sort readings chronologically by `unix_ts` (protects against replayed packets).
  2. Segment after the latest explicit `STEP_CHANGE` OR implicit upward refill/swap
     jump (>= 1.5 kg).
  3. Evaluate candidate lookback windows (15 min -> Full segment) requiring at least
     4 valid points and >= 5 min span.
  4. Test split-half homogeneity on each window (first-half vs. second-half OLS slope).
  5. Walk outward from the shortest valid window and select the widest contiguous
     homogeneous prefix — never jumping over a regime-shift boundary into stale data.
  6. Compute P10 / P50 / P90 depletion estimates from an 80% slope interval (z = 1.2816).
"""

# Z-score for an 80% central confidence interval (10th to 90th percentile)
_Z_80 = 1.2816
# Minimum upward mass jump (kg) treated as an unflagged cylinder swap/refill
_IMPLICIT_REFILL_JUMP_KG = 1.5
# Minimum valid sample count and time span (hours) for any candidate regression window
_MIN_WINDOW_POINTS = 4
_MIN_WINDOW_SPAN_HR = 5.0 / 60.0
_MIN_HALF_SPAN_HR = 2.0 / 60.0

_CANDIDATE_WINDOWS: list[tuple[str, int | None]] = [
    ("15 min", 900),
    ("30 min", 1800),
    ("1 hr", 3600),
    ("2 hr", 7200),
    ("4 hr", 14400),
    ("6 hr", 21600),
    ("Full segment", None),
]


def ols_rate(pts: list[dict]) -> dict | None:
    """Compute ordinary least squares regression of LPG consumption vs. time (hours).

    Returns a dict with:
      - `pts`: sample count
      - `dt_hr`: elapsed hours between first and last sample
      - `rate`: positive burn rate in kg/hr (negated mass slope)
      - `r2`: goodness-of-fit in [0, 1]
      - `se`: standard error of the slope (kg/hr)
    Returns `None` if there are fewer than 3 points or zero time variance.
    """
    n = len(pts)
    if n < 3:
        return None
    t0 = int(pts[0]["unix_ts"])
    xs = [(int(r["unix_ts"]) - t0) / 3600.0 for r in pts]
    ys = [float(r["gross_mass_kg"]) for r in pts]
    dt_hr = xs[-1] - xs[0]
    if dt_hr <= 0:
        return None

    x_mean = sum(xs) / n
    y_mean = sum(ys) / n
    sxx = sum((x - x_mean) ** 2 for x in xs)
    if sxx <= 1e-9:
        return None
    sxy = sum((x - x_mean) * (y - y_mean) for x, y in zip(xs, ys))
    slope_y = sxy / sxx      # negative when cylinder is losing mass (burning LPG)
    rate = -slope_y          # positive kg/hr consumption rate
    intercept = y_mean - slope_y * x_mean

    residuals = [y - (intercept + slope_y * x) for x, y in zip(xs, ys)]
    sse = sum(e * e for e in residuals)
    sst = sum((y - y_mean) ** 2 for y in ys)
    r2 = max(0.0, 1.0 - (sse / sst)) if sst > 1e-9 else 1.0
    se = ((sse / max(1, n - 2)) / sxx) ** 0.5 if n > 2 else 0.0
    return {"pts": n, "dt_hr": dt_hr, "rate": rate, "r2": r2, "se": se}


# Backwards-compatible internal alias
_ols_rate = ols_rate


def _fmt_hours(hours: float) -> str:
    """Format remaining duration as hours (< 48h) or days (>= 48h)."""
    if hours >= 48:
        return f"{hours / 24.0:.1f} d"
    return f"{hours:.1f} h"


def _empty_result(window_label: str, reason: str, pts_used: int, summary: str) -> dict:
    """Build a consistent non-ready forecast payload for UI consumers."""
    return {
        "ready": False,
        "window_label": window_label,
        "reason": reason,
        "rate_p50": None,
        "rate_p10": None,
        "rate_p90": None,
        "r2": None,
        "se": None,
        "pts_used": pts_used,
        "dt_hr": 0.0,
        "eta_p10": "—",
        "eta_p50": "—",
        "eta_p90": "—",
        "eta_p10_hrs": None,
        "eta_p50_hrs": None,
        "eta_p90_hrs": None,
        "summary": summary,
        "windows": [],
        "regime_trimmed": False,
    }


def _segment_since_last_swap(rows: list[dict]) -> list[dict]:
    """Sort readings chronologically and slice after the latest cylinder swap/refill."""
    ordered = sorted(
        rows,
        key=lambda r: (0 if r.get("unix_ts") else 1, int(r["unix_ts"] or 0)),
    )
    last_swap_idx = -1
    prev_mass: float | None = None
    for i, r in enumerate(ordered):
        quality = r.get("quality")
        raw_mass = r.get("gross_mass_kg")
        if quality == "STEP_CHANGE":
            last_swap_idx = i
            prev_mass = float(raw_mass) if raw_mass not in (None, "") else prev_mass
            continue
        if quality in ("OK_STABLE", "OK_NOISY") and raw_mass not in (None, ""):
            m_now = float(raw_mass)
            if prev_mass is not None and (m_now - prev_mass) >= _IMPLICIT_REFILL_JUMP_KG:
                # Start the new segment at index `i` (the first reading on the new cylinder)
                last_swap_idx = i - 1
            prev_mass = m_now
    return ordered[last_swap_idx + 1:] if last_swap_idx >= 0 else ordered


def compute_probabilistic_prediction(rows: list[dict], tare: float | None) -> dict:
    """Estimate current burn rate and P10/P50/P90 depletion ETA for one AeroChip."""
    seg = _segment_since_last_swap(rows)
    valid = [
        r for r in seg
        if r.get("time_synced") and r.get("unix_ts") and r.get("quality") in ("OK_STABLE", "OK_NOISY")
    ]
    if len(valid) < _MIN_WINDOW_POINTS:
        return _empty_result(
            window_label="Insufficient data",
            reason=f"Need at least {_MIN_WINDOW_POINTS} stable readings since the last cylinder swap (currently {len(valid)}).",
            pts_used=len(valid),
            summary="Collecting baseline readings…",
        )

    latest_ts = int(valid[-1]["unix_ts"])
    latest_mass = float(valid[-1]["gross_mass_kg"])

    window_results = []
    seen_sigs = set()
    for lbl, sec in _CANDIDATE_WINDOWS:
        pts = valid if sec is None else [r for r in valid if int(r["unix_ts"]) >= latest_ts - sec]
        if len(pts) < _MIN_WINDOW_POINTS:
            continue
        sig = (int(pts[0]["unix_ts"]), int(pts[-1]["unix_ts"]), len(pts))
        if sec is None and sig in seen_sigs:
            continue
        fit = ols_rate(pts)
        if not fit or fit["dt_hr"] < _MIN_WINDOW_SPAN_HR:
            continue
        seen_sigs.add(sig)

        # Split-half homogeneity test flags idle->active transitions or sudden rate shifts
        homogeneous = True
        half_note = "Steady"
        if len(pts) >= 6:
            mid = len(pts) // 2
            f1 = ols_rate(pts[:mid + 1])
            f2 = ols_rate(pts[mid:])
            if f1 and f2 and f1["dt_hr"] >= _MIN_HALF_SPAN_HR and f2["dt_hr"] >= _MIN_HALF_SPAN_HR:
                r1, r2_rate = max(0.0, f1["rate"]), max(0.0, f2["rate"])
                ref_max = max(r1, r2_rate)
                if ref_max > 0.08 and abs(r1 - r2_rate) > max(0.08, 0.45 * ref_max):
                    homogeneous = False
                    if r2_rate > r1 * 1.6:
                        half_note = "Rate rising"
                    elif r1 > r2_rate * 1.6:
                        half_note = "Rate falling"
                    else:
                        half_note = "Shifting"

        window_results.append({
            "label": lbl,
            "pts": fit["pts"],
            "dt_hr": round(fit["dt_hr"], 2),
            "rate": fit["rate"],
            "rate_display": round(max(0.0, fit["rate"]), 3),
            "r2": round(fit["r2"], 3),
            "se": round(fit["se"], 3),
            "homogeneous": homogeneous,
            "regime_note": half_note,
            "selected": False,
        })

    if not window_results:
        return _empty_result(
            window_label="Span < 5 min",
            reason="Need at least 5 minutes of synced readings to avoid acute narrow-window noise.",
            pts_used=len(valid),
            summary="Collecting ≥5 min span…",
        )

    # Walk outward from the shortest valid window and stop at the first non-homogeneous
    # boundary so stale pre-shift hours never dilute a newly active burn rate.
    widest_overall = window_results[-1]
    chosen = None
    for w in window_results:
        if w["homogeneous"]:
            chosen = w
        else:
            break

    if chosen is not None:
        trimmed = chosen["label"] != widest_overall["label"]
        if trimmed:
            brk = next((w for w in window_results if not w["homogeneous"]), widest_overall)
            reason = (
                f"Auto-selected {chosen['label']} ({chosen['pts']} pts, {chosen['dt_hr']:.1f}h) — "
                f"stopped before {brk['label']} because consumption shifted ({brk['regime_note'].lower()})."
            )
        else:
            reason = (
                f"Auto-selected {chosen['label']} ({chosen['pts']} pts, {chosen['dt_hr']:.1f}h) — "
                f"trend is statistically steady across the full lookback (R²={chosen['r2']:.2f})."
            )
    else:
        chosen = next((w for w in window_results if w["pts"] >= 6), window_results[0])
        trimmed = True
        reason = (
            f"Recent consumption is shifting — using {chosen['label']} "
            f"({chosen['pts']} pts) to track the current regime without over-reacting to single spikes."
        )

    chosen["selected"] = True
    rate_p50 = max(0.0, chosen["rate"])

    clean_windows = [
        {
            "label": w["label"],
            "pts": w["pts"],
            "dt_hr": w["dt_hr"],
            "rate_kg_hr": w["rate_display"],
            "r2": w["r2"],
            "se": w["se"],
            "homogeneous": w["homogeneous"],
            "regime_note": w["regime_note"],
            "selected": w["selected"],
        }
        for w in window_results
    ]

    if rate_p50 <= 0.01:
        return {
            "ready": True,
            "window_label": chosen["label"],
            "reason": reason,
            "rate_p50": 0.0,
            "rate_p10": 0.0,
            "rate_p90": 0.0,
            "r2": chosen["r2"],
            "se": chosen["se"],
            "pts_used": chosen["pts"],
            "dt_hr": chosen["dt_hr"],
            "eta_p10": "Idle",
            "eta_p50": "Idle",
            "eta_p90": "Idle",
            "eta_p10_hrs": None,
            "eta_p50_hrs": None,
            "eta_p90_hrs": None,
            "summary": "Idle / minimal recent burn",
            "windows": clean_windows,
            "regime_trimmed": trimmed,
        }

    # Combine regression slope SE with a minimum uncertainty floor (8%) and clamp margin
    margin = max(rate_p50 * 0.14, min(rate_p50 * 0.70, _Z_80 * max(chosen["se"], rate_p50 * 0.08)))
    rate_fast = rate_p50 + margin
    rate_slow = max(0.015, rate_p50 * 0.30, rate_p50 - margin)

    # Never fabricate remaining LPG or depletion time when tare weight is unknown
    if tare is None:
        return {
            "ready": True,
            "window_label": chosen["label"],
            "reason": reason,
            "rate_p50": round(rate_p50, 2),
            "rate_p10": round(rate_fast, 2),
            "rate_p90": round(rate_slow, 2),
            "r2": chosen["r2"],
            "se": chosen["se"],
            "pts_used": chosen["pts"],
            "dt_hr": chosen["dt_hr"],
            "eta_p10": "Set tare",
            "eta_p50": "Set tare",
            "eta_p90": "Set tare",
            "eta_p10_hrs": None,
            "eta_p50_hrs": None,
            "eta_p90_hrs": None,
            "summary": f"~{rate_p50:.2f} kg/hr (set tare for time left)",
            "windows": clean_windows,
            "regime_trimmed": trimmed,
        }

    rem = max(0.0, latest_mass - tare)
    h_p10 = rem / rate_fast
    h_p50 = rem / rate_p50
    h_p90 = rem / rate_slow

    return {
        "ready": True,
        "window_label": chosen["label"],
        "reason": reason,
        "rate_p50": round(rate_p50, 2),
        "rate_p10": round(rate_fast, 2),
        "rate_p90": round(rate_slow, 2),
        "r2": chosen["r2"],
        "se": chosen["se"],
        "pts_used": chosen["pts"],
        "dt_hr": chosen["dt_hr"],
        "eta_p10": _fmt_hours(h_p10),
        "eta_p50": _fmt_hours(h_p50),
        "eta_p90": _fmt_hours(h_p90),
        "eta_p10_hrs": round(h_p10, 2),
        "eta_p50_hrs": round(h_p50, 2),
        "eta_p90_hrs": round(h_p90, 2),
        "summary": f"~{_fmt_hours(h_p10)} – {_fmt_hours(h_p90)} left",
        "windows": clean_windows,
        "regime_trimmed": trimmed,
    }
