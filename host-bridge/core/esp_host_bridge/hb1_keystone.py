"""HB1 frames for the Keystone pages: T=AI (status) and T=AICAP (one caption).

The contract is contracts/hb1/README.md. Keystone's JSON API is unofficial and unversioned, so every field
is read defensively: anything missing or of the wrong type becomes an empty field, which the display
shows as a dash. Free text travels base64 so it arrives exactly, '/' and '|' included.
"""

from __future__ import annotations

import base64
from typing import Any, Dict, Mapping, Optional

from .runtime import build_hb1_frame

DESC_MAX_CHARS = 280
TAGS_MAX_CHARS = 200
CAMERA_MAX_CHARS = 64
EVENT_ID_MAX_CHARS = 64


def _b64(text: Any, max_chars: Optional[int] = None) -> str:
    if not isinstance(text, str) or not text:
        return ""
    if max_chars is not None:
        text = text[:max_chars]
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def _flag(value: Any) -> str:
    if isinstance(value, bool):
        return "1" if value else "0"
    return ""


def _count(value: Any) -> str:
    # bool is an int in Python; a flag where a number belongs is a wrong type, not 0 or 1.
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return ""
    if value < 0:
        return ""
    return str(int(value))


def _section(data: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    value = data.get(key) if isinstance(data, Mapping) else None
    return value if isinstance(value, Mapping) else {}


def keystone_ai_fields(
    status: Mapping[str, Any],
    *,
    uptime_s: Optional[float] = None,
    vision_ok: Optional[bool] = None,
) -> Dict[str, str]:
    """Maps Keystone's /api/status (v0.1.2 shape) to the T=AI fields.

    uptime_s comes from the container's start time and vision_ok from Host Bridge's own health check of the
    vision server: Keystone's status reports neither.
    """
    status = status if isinstance(status, Mapping) else {}
    control = _section(status, "control")
    search = _section(status, "search")
    worker = _section(status, "worker")
    vision = _section(status, "vision")
    providers = _section(_section(status, "acceleration"), "activeProviders")

    searches = ""
    text_queries = _count(search.get("queriesServed"))
    image_queries = _count(search.get("imageQueriesServed"))
    if text_queries or image_queries:
        searches = str(int(text_queries or 0) + int(image_queries or 0))

    proc = ";".join(
        f"{role}:{provider}"
        for role, provider in sorted(providers.items())
        if isinstance(role, str) and isinstance(provider, str) and role and provider
    )
    version = status.get("version")

    return {
        "ADOPT": _flag(control.get("adopted")),
        "CONSOLE": _b64(control.get("consoleName")),
        "PROTECT": _flag(control.get("connected")),
        "VER": version if isinstance(version, str) else "",
        "UP": _count(uptime_s),
        "VLM": _flag(vision_ok),
        "VLMNAME": _b64(vision.get("model")),
        "CAPOK": _count(worker.get("completed")),
        "CAPFAIL": _count(worker.get("failed")),
        "CAPAVG": _count(worker.get("avgLatencyMs")),
        "CAPLAST": _count(worker.get("lastLatencyMs")),
        "QUEUE": _count(worker.get("queued")),
        "SEARCH": searches,
        "IDX": _flag(_section(search, "semanticIndex").get("ready")),
        "PROC": _b64(proc),
    }


def keystone_aicap_fields(event: Mapping[str, Any]) -> Dict[str, str]:
    """Maps one event from Keystone's /api/events to the T=AICAP fields."""
    event = event if isinstance(event, Mapping) else {}
    event_id = event.get("eventId")
    timestamp_ms = event.get("timestamp")
    camera = event.get("cameraName") or event.get("cameraId")
    tags = event.get("tags")
    tag_text = ""
    if isinstance(tags, list):
        tag_text = ", ".join(t for t in tags if isinstance(t, str) and t)
    return {
        "ID": event_id[:EVENT_ID_MAX_CHARS] if isinstance(event_id, str) else "",
        "TS": _count(timestamp_ms // 1000) if isinstance(timestamp_ms, int) and not isinstance(timestamp_ms, bool) else "",
        "CAM": _b64(camera, CAMERA_MAX_CHARS),
        "DESC": _b64(event.get("description"), DESC_MAX_CHARS),
        "TAGS": _b64(tag_text, TAGS_MAX_CHARS),
        "MS": _count(event.get("elapsedMs")),
    }


def build_hb1_ai_frame(
    status: Mapping[str, Any],
    seq: int,
    *,
    uptime_s: Optional[float] = None,
    vision_ok: Optional[bool] = None,
) -> str:
    return build_hb1_frame("AI", seq, **keystone_ai_fields(status, uptime_s=uptime_s, vision_ok=vision_ok))


def build_hb1_aicap_frame(event: Mapping[str, Any], seq: int) -> str:
    return build_hb1_frame("AICAP", seq, **keystone_aicap_fields(event))
