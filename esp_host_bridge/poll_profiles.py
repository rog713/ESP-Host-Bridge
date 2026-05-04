from __future__ import annotations

from typing import Any

POLL_PROFILE_STANDARD = "standard"
POLL_PROFILE_SPORT = "sport"
POLL_PROFILE_LUDICROUS = "ludicrous"
POLL_PROFILE_MANUAL = "manual"
POLL_PROFILE_CHOICES = (
    POLL_PROFILE_STANDARD,
    POLL_PROFILE_SPORT,
    POLL_PROFILE_LUDICROUS,
    POLL_PROFILE_MANUAL,
)

POLL_BUCKET_TRANSPORT = "transport"
POLL_BUCKET_FAST = "fast"
POLL_BUCKET_MEDIUM = "medium"
POLL_BUCKET_SLOW = "slow"

POLL_PROFILE_LABELS = {
    POLL_PROFILE_STANDARD: "Standard",
    POLL_PROFILE_SPORT: "Sport",
    POLL_PROFILE_LUDICROUS: "Ludicrous",
    POLL_PROFILE_MANUAL: "Manual",
}

_BUCKET_MULTIPLIERS = {
    POLL_BUCKET_TRANSPORT: {
        POLL_PROFILE_STANDARD: 1.0,
        POLL_PROFILE_SPORT: 0.75,
        POLL_PROFILE_LUDICROUS: 0.5,
    },
    POLL_BUCKET_FAST: {
        POLL_PROFILE_STANDARD: 1.0,
        POLL_PROFILE_SPORT: 0.5,
        POLL_PROFILE_LUDICROUS: 0.25,
    },
    POLL_BUCKET_MEDIUM: {
        POLL_PROFILE_STANDARD: 1.0,
        POLL_PROFILE_SPORT: 0.6,
        POLL_PROFILE_LUDICROUS: 0.4,
    },
    POLL_BUCKET_SLOW: {
        POLL_PROFILE_STANDARD: 1.0,
        POLL_PROFILE_SPORT: 2.0 / 3.0,
        POLL_PROFILE_LUDICROUS: 1.0 / 3.0,
    },
}

_PROFILE_FLOORS = {
    POLL_BUCKET_TRANSPORT: 0.5,
    POLL_BUCKET_FAST: 0.5,
    POLL_BUCKET_MEDIUM: 2.0,
    POLL_BUCKET_SLOW: 5.0,
}

_FLOAT_MATCH_EPSILON = 1e-6


def normalize_poll_profile(value: Any, default: str = POLL_PROFILE_STANDARD) -> str:
    token = str(value or "").strip().lower()
    return token if token in POLL_PROFILE_CHOICES else default


def poll_profile_label(profile: Any) -> str:
    normalized = normalize_poll_profile(profile)
    return POLL_PROFILE_LABELS.get(normalized, POLL_PROFILE_LABELS[POLL_PROFILE_STANDARD])


def poll_profile_is_manual(profile: Any) -> bool:
    return normalize_poll_profile(profile) == POLL_PROFILE_MANUAL


def _safe_float(value: Any, default: float) -> float:
    try:
        return float(str(value).strip())
    except Exception:
        return default


def profile_scaled_interval(
    default_interval: Any,
    *,
    profile: Any,
    bucket: str,
    floor: float | None = None,
) -> float:
    base_interval = max(0.0, _safe_float(default_interval, 0.0))
    if base_interval <= 0.0:
        return 0.0
    normalized_profile = normalize_poll_profile(profile)
    if normalized_profile == POLL_PROFILE_MANUAL:
        normalized_profile = POLL_PROFILE_STANDARD
    normalized_bucket = str(bucket or "").strip().lower()
    multiplier = float((_BUCKET_MULTIPLIERS.get(normalized_bucket) or {}).get(normalized_profile, 1.0))
    scaled = base_interval * max(0.0, multiplier)
    floor_value = _PROFILE_FLOORS.get(normalized_bucket) if floor is None else max(0.0, float(floor))
    if floor_value and scaled > 0.0:
        scaled = max(float(floor_value), scaled)
    return round(scaled, 3)


def interval_uses_default(value: Any, default_interval: Any) -> bool:
    try:
        current = float(str(value).strip())
        default_value = float(str(default_interval).strip())
    except Exception:
        return False
    return abs(current - default_value) <= _FLOAT_MATCH_EPSILON


def resolve_profile_interval(
    value: Any,
    *,
    default_interval: Any,
    profile: Any,
    bucket: str,
    floor: float | None = None,
) -> float:
    current = max(0.0, _safe_float(value, _safe_float(default_interval, 0.0)))
    if poll_profile_is_manual(profile):
        if current <= 0.0:
            return 0.0
        return current
    if _safe_float(default_interval, 0.0) <= 0.0:
        return 0.0
    return profile_scaled_interval(default_interval, profile=profile, bucket=bucket, floor=floor)
