"""Where the Pages editor's work is kept, and what the agent needs from it.

One JSON file beside Host Bridge's config (display_layout.json): the editor's draft (layout.Layout.to_dict), the last
layout sent to the display (its text, number and time) and the display's answer to it. The web UI writes it; the
agent reads the last sent layout at start (--layout-file) to know which PAGE_n views are workload lists.
"""

from __future__ import annotations

import base64
import json
import logging
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

from . import layout as L

FILE_NAME = "display_layout.json"


def store_path_for(cfg_path: Path) -> Path:
    return Path(cfg_path).with_name(FILE_NAME)


def list_pages(text: str) -> Dict[str, str]:
    """The VIEW names of a layout's workload lists and what they list: {"PAGE_2": "DOCKER"}. Empty when the text is
    not a layout."""
    try:
        parsed = L.parse(text)
    except L.LayoutError:
        return {}
    return {f"PAGE_{p.id[1:]}": p.kind for p in parsed.pages if p.kind in ("DOCKER", "VMS")}


def agent_command(number: int, text: str) -> str:
    """The line the web UI writes on the agent's standard input to send a layout."""
    return f"layout {int(number)} {base64.b64encode(text.encode('utf-8')).decode('ascii')}"


def parse_agent_command(rest: str) -> Optional[tuple[int, str]]:
    """The number and text of a "layout" command's arguments, or None."""
    parts = rest.split()
    if len(parts) != 2:
        return None
    try:
        return int(parts[0]), base64.b64decode(parts[1], validate=True).decode("utf-8")
    except (ValueError, UnicodeError):
        return None


class LayoutStore:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    def load(self) -> Dict[str, Any]:
        with self._lock:
            return self._read()

    def _read(self) -> Dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            data = {}
        except (OSError, ValueError) as e:
            logging.warning("display layout store unreadable (%s); starting from the default", e)
            data = {}
        if not isinstance(data, dict):
            data = {}
        draft = data.get("draft")
        try:
            draft = L.from_dict(draft).to_dict() if isinstance(draft, dict) else None
        except L.LayoutError:
            # A draft the editor saved before a rule changed: kept as it is, the editor shows what is wrong.
            pass
        data["draft"] = draft if isinstance(draft, dict) else L.default_layout().to_dict()
        data.setdefault("sent", None)
        data.setdefault("answer", None)
        return data

    def _write(self, data: Dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
        tmp.replace(self.path)

    def save_draft(self, draft: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            data = self._read()
            data["draft"] = draft
            self._write(data)
            return data

    def record_sent(self, text: str, number: int) -> None:
        with self._lock:
            data = self._read()
            data["sent"] = {"text": text, "number": int(number), "at": time.time()}
            data["answer"] = None
            self._write(data)

    def record_answer(self, answer: Dict[str, Any]) -> None:
        with self._lock:
            data = self._read()
            data["answer"] = dict(answer)
            self._write(data)

    def next_number(self) -> int:
        sent = self.load().get("sent") or {}
        try:
            return int(sent.get("number") or 0) + 1
        except (TypeError, ValueError):
            return 1

    def sent_text(self) -> str:
        sent = self.load().get("sent") or {}
        return str(sent.get("text") or "")
