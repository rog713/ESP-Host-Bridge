"""The display panel's feed: what the agent sends the display and what the display shows, passed to the web page.

The agent (a child of the web UI) writes one log line per event, marked HBFEED, when started with --display-feed:
every line it writes to the display's port ("tx"), the display's frames that say what it shows or how it is set
("rx": VIEW, DEV, CFG, ESP=BOOT), each finished screenshot ("shot") and short notes ("note"). The web UI keeps them in
a DisplayFeed instead of its log, and the page's display panel replays them into the display's own UI code
(display_panel/hk_panel.wasm), so it draws from exactly the bytes the display received.

The web UI asks the agent for a screenshot by writing "shot" to the agent's standard input, and sends a page layout by
writing "layout <number> <base64 text>" (layout_store.agent_command); the agent's notes about layouts come back as
"layout" events, the display's answers as its T=LAYOUT frames.

The Firmware tab's commands (update, core, set, wifi, wake, get; display_jobs.py) go the same way, and their progress
comes back as "fw" events, kept per job (jobs()).
"""

from __future__ import annotations

import base64
import json
import logging
import queue
import sys
import threading
import time
from collections import deque
from typing import Any, Callable, Deque, Dict, List, Optional

from .layout import parse_answer

MARK = "HBFEED "
FEED_MAX = 1500                 # entries kept: about 20 minutes of a version 2 link (one SYS a second and the rest)
RX_TYPES = ("VIEW", "DEV", "CFG", "LAYOUT")
# An update's image data (about 450 lines of 3.8 KB) would push everything else out of the feed: its progress comes as
# "fw" events instead.
def _quiet_tx(line: str) -> bool:
    return line.startswith("HB1|T=UPD|") and "|OP=DATA|" in line
COMMANDS = ("shot", "layout", "update", "core", "set", "wifi", "wake", "get")   # display_jobs.py has the rest

_log = logging.getLogger("esp_host_bridge.feed")


def _emit(kind: str, **fields: Any) -> None:
    _log.info("%s%s", MARK, json.dumps({"k": kind, "t": round(time.time(), 3), **fields}, separators=(",", ":")))


class FeedWriter:
    """The agent's half: turns link events into HBFEED log lines."""

    def tx(self, text: str) -> None:
        for line in text.splitlines():
            line = line.strip()
            if not line or _quiet_tx(line):
                continue
            if line.startswith("HB1|T=WIFI|"):
                # The Wake Host password never reaches the log or the page.
                line = "|".join("PASS=*" if p.startswith("PASS=") and p != "PASS=" else p for p in line.split("|"))
            _emit("tx", line=line)

    def rx(self, line: str) -> None:
        if line.startswith("ESP=BOOT") or any(line.startswith(f"HB1|T={t}|") for t in RX_TYPES):
            _emit("rx", line=line)

    def shot(self, shot: Dict[str, Any]) -> None:
        _emit("shot", shot=shot)

    def note(self, text: str) -> None:
        _emit("note", text=text)

    def layout_note(self, text: str) -> None:
        _emit("layout", text=text)

    def fw(self, job: str, phase: str, message: str, **fields: Any) -> None:
        """A firmware or settings job's progress (display_jobs.py): job update, core or display."""
        _emit("fw", job=job, phase=phase, text=message, **fields)


class CommandReader:
    """The agent's half of the way back: reads commands from standard input on its own thread into a queue."""

    def __init__(self, stream: Any = None) -> None:
        self.stream = stream if stream is not None else sys.stdin
        self.commands: "queue.Queue[str]" = queue.Queue()
        self.closed = threading.Event()   # standard input ended: the web UI that started the agent is gone
        self._thread = threading.Thread(target=self._run, name="hb-feed-commands", daemon=True)

    def start(self) -> "CommandReader":
        self._thread.start()
        return self

    def _run(self) -> None:
        try:
            for raw in self.stream:
                # The command word is matched in any case; its arguments (base64) are kept as they are.
                text = str(raw).strip()
                word, _, rest = text.partition(" ")
                if word.lower() in COMMANDS:
                    self.commands.put(word.lower() + (" " + rest.strip() if rest.strip() else ""))
        except (OSError, ValueError):
            pass
        self.closed.set()

    def drain(self) -> List[str]:
        out = []
        while True:
            try:
                out.append(self.commands.get_nowait())
            except queue.Empty:
                return out


def parse_mark(line: str) -> Optional[Dict[str, Any]]:
    """The event in an agent log line, or None when the line is not a feed line."""
    pos = line.find(MARK)
    if pos < 0 or pos > 40:   # after a timestamp and a level at most
        return None
    try:
        event = json.loads(line[pos + len(MARK):])
    except ValueError:
        return None
    return event if isinstance(event, dict) and isinstance(event.get("k"), str) else None


def _b64_name(token: str) -> str:
    try:
        return base64.b64decode(token, validate=True).decode("utf-8")
    except (ValueError, UnicodeError):
        return ""


def work_names(fields: Dict[str, str]) -> Dict[str, List[str]]:
    """The container and VM names a WORK frame lists (version 2 DOCK/VMS, version 1 DOCKTXT/VMSTXT), per list it
    holds; a list the frame does not carry is left out."""
    out: Dict[str, List[str]] = {}
    for key_v2, key_v1, name in (("DOCK", "DOCKTXT", "docker"), ("VMS", "VMSTXT", "vms")):
        if key_v2 in fields:
            items = [i for i in fields[key_v2].split(";") if i]
            out[name] = [n for n in (_b64_name(i.split(",", 1)[0]) for i in items) if n]
        elif key_v1 in fields:
            items = [i for i in fields[key_v1].split(";") if i]
            out[name] = [i.split("/", 1)[0] for i in items if i.split("/", 1)[0]]
    return out


def _hb1_fields(line: str) -> Dict[str, str]:
    fields: Dict[str, str] = {}
    for part in line.split("|")[1:]:
        if "=" in part:
            key, value = part.split("=", 1)
            fields.setdefault(key, value)
    return fields


class DisplayFeed:
    """The web UI's half: the latest events for the page, and what they say about the display."""

    def __init__(self, maxlen: int = FEED_MAX, clock: Callable[[], float] = time.time) -> None:
        self.clock = clock
        self._lock = threading.Lock()
        self._entries: Deque[Dict[str, Any]] = deque(maxlen=maxlen)
        self._next_id = 1
        self.view = ""
        self.dev: Dict[str, str] = {}
        self.host_proto = 1
        self._shot: Optional[Dict[str, Any]] = None
        self._shot_note = ""
        self._shot_asked_at: Optional[float] = None
        # Layouts: the display's last T=LAYOUT answer, the agent's last note, and the names the host last sent.
        self.layout_answer: Optional[Dict[str, Any]] = None
        self.layout_note: Optional[Dict[str, Any]] = None
        self.names: Dict[str, List[str]] = {"docker": [], "vms": []}
        # The Firmware tab: the last "fw" event of each job (update, core, display).
        self._jobs: Dict[str, Dict[str, Any]] = {}

    def ingest(self, event: Dict[str, Any]) -> None:
        kind = event.get("k")
        t = float(event.get("t") or self.clock())
        with self._lock:
            if kind in ("tx", "rx"):
                line = str(event.get("line") or "")
                fields = _hb1_fields(line) if line.startswith("HB1|") else {}
                frame = fields.get("T", "")
                if kind == "rx" and frame == "VIEW":
                    self.view = fields.get("PAGE", "") or self.view
                elif kind == "rx" and frame == "DEV":
                    self.dev = fields
                elif kind == "rx" and line.startswith("ESP=BOOT"):
                    self.dev = {}
                elif kind == "tx" and frame == "HELLO":
                    self.host_proto = 2 if fields.get("PROTO", "") == "2" else 1
                elif kind == "tx" and frame == "WORK":
                    self.names.update(work_names(fields))
                elif kind == "rx" and frame == "LAYOUT":
                    answer = parse_answer(fields)
                    if answer is not None:
                        self.layout_answer = {**answer, "at": t}
                        # The display draws a layout it answered OK; its next DEV says the same.
                        if answer["ok"] and answer["number"] is not None and self.dev:
                            self.dev["LAYOUT"] = str(answer["number"])
                self._entries.append({"id": self._next_id, "t": t, "dir": kind, "line": line})
                self._next_id += 1
            elif kind == "shot" and isinstance(event.get("shot"), dict):
                self._shot = dict(event["shot"])
                self._shot_note = ""
                self._shot_asked_at = None
            elif kind == "fw":
                job = str(event.get("job") or "")
                if job:
                    # Progress lines carry only what changed: keep what the job's earlier events said.
                    self._jobs[job] = {**self._jobs.get(job, {}),
                                       **{k: v for k, v in event.items() if k not in ("k", "t")}, "at": t}
            elif kind == "layout":
                self.layout_note = {"text": str(event.get("text") or ""), "at": t}
            elif kind == "note":
                self._shot_note = str(event.get("text") or "")
                self._shot_asked_at = None

    def asked(self) -> None:
        with self._lock:
            self._shot_asked_at = self.clock()
            self._shot_note = ""

    def layout_status(self) -> Dict[str, Any]:
        """What the editor needs to know about the display and its layouts."""
        with self._lock:
            reported = self.dev.get("LAYOUT")
            return {
                "connected": bool(self.dev),
                "fw": self.dev.get("FW", ""),
                "caps": [c for c in self.dev.get("CAPS", "").split(",") if c],
                "layout": int(reported) if reported is not None and reported.isdigit() else None,
                "answer": None if self.layout_answer is None else dict(self.layout_answer),
                "note": None if self.layout_note is None else dict(self.layout_note),
                "names": {k: list(v) for k, v in self.names.items()},
            }

    def dev_fields(self) -> Dict[str, str]:
        with self._lock:
            return dict(self.dev)

    def jobs(self) -> Dict[str, Dict[str, Any]]:
        with self._lock:
            return {k: dict(v) for k, v in self._jobs.items()}

    def forget_job(self, job: str) -> None:
        with self._lock:
            self._jobs.pop(job, None)

    def caps(self) -> List[str]:
        with self._lock:
            return [c for c in self.dev.get("CAPS", "").split(",") if c]

    def since(self, since_id: int) -> Dict[str, Any]:
        with self._lock:
            entries = [e for e in self._entries if e["id"] >= since_id]
            first = self._entries[0]["id"] if self._entries else self._next_id
            shot = self._shot
            asked = self._shot_asked_at
            # No answer in 15 s: the agent or the display did not take the request.
            if asked is not None and self.clock() - asked > 15.0:
                self._shot_asked_at = asked = None
                self._shot_note = "No screenshot came back"
            return {
                "entries": entries,
                "next": self._next_id,
                "first": first,
                "now": self.clock(),
                "view": self.view,
                "display_proto": 2 if self.dev.get("PROTO", "") == "2" else 1,
                "host_proto": self.host_proto,
                "fw": self.dev.get("FW", ""),
                "caps": [c for c in self.dev.get("CAPS", "").split(",") if c],
                "shot": None if shot is None else {k: v for k, v in shot.items() if k != "rgb565"},
                "shot_pending": asked is not None,
                "shot_note": self._shot_note,
            }

    def shot(self) -> Optional[Dict[str, Any]]:
        with self._lock:
            return None if self._shot is None else dict(self._shot)
