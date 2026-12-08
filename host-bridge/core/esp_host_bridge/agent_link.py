"""The agent's serial link to the display, as separate jobs so that none can hold up another.

- Telemetry (telemetry/, one thread per source): reads the host, each source on its own interval with a hard timeout,
  into a locked latest-values store.
- SnapshotPoller (thread): turns the store into the latest snapshot once a tick; it does no I/O.
- LinkReader (thread, one per connection): reads the port all the time and hands each complete line to DisplayLink.
- CommandRunner (a short-lived thread per command): runs Docker, VM and host commands away from the link and answers
  version 2 commands with T=ACK.
- FrameSender (the main loop): sends frames from the latest snapshot on the schedule of the display's HB1 version;
  it never polls.

Every write to the port goes through LinkPort's one lock. HB1 version 1 (ESPHome displays) keeps its wire behaviour:
one frame a second in turn (HELLO, SYS, WORK), only HELLO while the display sleeps, the bare "\\n" probe, CMD= lines.
A connection switches to version 2 (hb1_v2.py) when the display sends DEV with PROTO>=2. Whatever is sent, the log
gets the version 1 frame line every second, as the web page reads the agent's log.
"""

from __future__ import annotations

import copy
import logging
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from . import display_jobs, hb1_shot, hb1_v2, layout_store
from . import layout as layout_mod
from . import runtime as rt
from .display_feed import CommandReader, FeedWriter
from .integrations import CommandOutcome
from .telemetry import ViewState
from .telemetry.providers import build_telemetry
from .runtime import (
    DISPLAY_STATE_COMMANDS,
    RX_BUFFER_KEEP_BYTES,
    RX_BUFFER_MAX_BYTES,
    SERIAL_RETRY_SECONDS,
    SLEEP_SERIAL_PROBE_SECONDS,
    DisplayCommandSettings,
    RuntimeState,
    SerialException,
    build_usb_status_frames,
    maybe_build_browser_metrics_line,
    maybe_build_integration_health_line,
    note_display_boot,
    note_hb1_frame,
    parse_hb1_line,
    rearm_hb1_link,
    should_write_usb_frame,
    write_power_hello,
)

# How long the reader waits when the port has nothing, and the main loop between looks at the schedule.
READ_IDLE_S = 0.02
SEND_TICK_S = 0.05
LOCKED_PORT_RETRY_S = 10.0   # another agent holds the port: look again this often
SERIAL_ERRORS = (SerialException, OSError)


def _tick_period(args: Any) -> float:
    # As the version 1 loop always did: once per --interval, never faster than twice a second.
    return max(0.5, float(getattr(args, "interval", 1.0) or 1.0))


@dataclass(frozen=True)
class Snapshot:
    generation: int  # counts up with every poll, so the sender can tell a new snapshot cheaply
    data: Dict[str, Any]


class SnapshotPoller:
    """Builds the latest snapshot from the telemetry store on its own thread; readers take it under a lock."""

    def __init__(self, args: Any, state: RuntimeState, telemetry_factory: Optional[Callable[..., Any]] = None) -> None:
        self.args = args
        self.state = state
        self.telemetry_factory = telemetry_factory
        self._lock = threading.Lock()
        self._latest: Optional[Snapshot] = None
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def poll_once(self, now: Optional[float] = None) -> None:
        data = rt.poll_runtime_snapshot(self.args, self.state, now=now)
        data["host_ip"] = rt._iface_ipv4_address(self.state.active_iface)
        with self._lock:
            generation = (self._latest.generation + 1) if self._latest else 1
            self._latest = Snapshot(generation, data)

    def latest(self) -> Optional[Snapshot]:
        with self._lock:
            return self._latest

    def poll_soon(self) -> None:
        """Polls now instead of at the next interval (the display woke and wants fresh data)."""
        self._wake.set()

    def _view(self) -> ViewState:
        page = str(self.state.hb1_active_page or "").upper()
        # A workload list page of the display's layout polls as the built-in list it filters; every HOME page
        # (HOME_2 ... with several) is HOME.
        page = self.state.layout_list_pages.get(page, page)
        if page.startswith("HOME_"):
            page = "HOME"
        return ViewState(page=page, sleeping=bool(self.state.display_sleeping))

    def start(self) -> None:
        factory = self.telemetry_factory or build_telemetry
        telemetry = factory(self.args, view=self._view)
        telemetry.log_report()
        telemetry.start()
        self.state.telemetry = telemetry
        self._thread = threading.Thread(target=self._run, name="hb-poller", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self.state.telemetry is not None:
            self.state.telemetry.stop()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.poll_once()
            except Exception as e:
                logging.warning("%s", e)
            self._wake.wait(_tick_period(self.args))
            self._wake.clear()


class LinkPort:
    """One open serial port. Writes from the sender, the command workers and the power HELLO share one lock so their
    lines never interleave. A read or write error marks the port failed; the main loop then reconnects.
    """

    def __init__(self, ser: Any, on_write: Optional[Callable[[str], None]] = None) -> None:
        self.ser = ser
        self.on_write = on_write   # the display panel's feed: every line, as written
        self._write_lock = threading.Lock()
        self.failed = threading.Event()
        self.error: Optional[BaseException] = None

    def write(self, text: str, flush: bool = False) -> None:
        # No flush (tcdrain): it has no time limit, and a display that stopped reading while its USB stays up would
        # hold the lock, and with it the whole link, for good. The port's write timeout bounds each write instead.
        # The feed hears of the line after the lock is let go, so a slow reader of the feed never stalls the link.
        del flush
        with self._write_lock:
            self.ser.write(text.encode("utf-8", errors="ignore"))
        if self.on_write is not None:
            self.on_write(text)

    def probe(self) -> None:
        """The bare newline a sleeping version 1 display gets, so a dead port is noticed."""
        self.write("\n", flush=True)

    def read_available(self) -> bytes:
        waiting = self.ser.in_waiting
        return self.ser.read(waiting) if waiting > 0 else b""

    def fail(self, error: BaseException) -> None:
        if not self.failed.is_set():
            self.error = error
            self.failed.set()

    def close(self) -> None:
        try:
            self.ser.close()
        except Exception:
            pass


class LinkReader:
    """Reads the port continuously on its own thread and hands complete lines to on_line."""

    def __init__(self, port: LinkPort, on_line: Callable[[str], None]) -> None:
        self.port = port
        self.on_line = on_line
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="hb-reader", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        buf = ""
        while not self._stop.is_set() and not self.port.failed.is_set():
            try:
                data = self.port.read_available()
            except SERIAL_ERRORS as e:
                self.port.fail(e)
                return
            if not data:
                self._stop.wait(READ_IDLE_S)
                continue
            buf = self._dispatch(buf + data.decode("utf-8", errors="ignore"))

    def _dispatch(self, buf: str) -> str:
        while "\n" in buf:
            raw, buf = buf.split("\n", 1)
            line = raw.strip("\r").strip()
            if not line:
                continue
            try:
                self.on_line(line)
            except Exception as e:
                logging.warning("display line not handled (%s): %s", e, line)
        # A line that never ends is dropped rather than kept growing (as process_usb_commands does).
        return buf[-RX_BUFFER_KEEP_BYTES:] if len(buf) > RX_BUFFER_MAX_BYTES else buf


class CommandRunner:
    """Runs each display command on its own short-lived thread, so a slow Docker or VM call holds up neither reading
    nor sending. A version 2 command (with an ID) is answered exactly once: with its outcome, or "No answer in time"
    if it is still running at the deadline (the display waits 15 s).
    """

    def __init__(self, answer: Callable[[int, CommandOutcome], None], deadline_s: float = hb1_v2.ACK_DEADLINE_S) -> None:
        self.answer = answer
        self.deadline_s = deadline_s

    def submit(self, cmd_id: Optional[int], job: Callable[[], CommandOutcome]) -> None:
        answered = threading.Lock()  # taken by whichever answers first: the job or the deadline

        def finish(outcome: CommandOutcome) -> None:
            if cmd_id is not None and answered.acquire(blocking=False):
                self.answer(cmd_id, outcome)

        timer: Optional[threading.Timer] = None
        if cmd_id is not None:
            timer = threading.Timer(self.deadline_s, finish, args=(CommandOutcome(False, "No answer in time"),))
            timer.daemon = True

        def work() -> None:
            try:
                outcome = job()
            except Exception as e:
                logging.warning("display command failed (%s)", e)
                outcome = CommandOutcome(False, rt._command_message(e) or "Failed")
            if timer is not None:
                timer.cancel()
            finish(outcome)

        threading.Thread(target=work, name=f"hb-cmd-{cmd_id if cmd_id is not None else 'v1'}", daemon=True).start()
        if timer is not None:
            timer.start()


class DisplayLink:
    """What one serial connection knows about the display: the HB1 version it speaks (1 until DEV says 2; back to 1
    on ESP=BOOT) and its version 2 schedule. Handles every line the reader passes on.
    """

    def __init__(
        self,
        state: RuntimeState,
        port: LinkPort,
        settings: DisplayCommandSettings,
        *,
        on_change: Callable[[], None] = lambda: None,
        poll_soon: Callable[[], None] = lambda: None,
        feed: Optional[FeedWriter] = None,
        tap_for: Callable[[], Optional[display_jobs.LineTap]] = lambda: None,
        on_dev_heard: Callable[[Dict[str, str]], None] = lambda fields: None,
        sending_update: Callable[[], bool] = lambda: False,
    ) -> None:
        self.feed = feed
        # A firmware job (display_jobs.py) takes its frames off the link; while an image is sent, the display's
        # commands wait (an answer would be one line too many for its receive buffer).
        self.tap_for = tap_for
        self.on_dev_heard = on_dev_heard
        self.sending_update = sending_update
        self.shots = hb1_shot.ShotAssembler()
        self._sent_layouts: Dict[int, str] = {}   # layouts sent, by number, until the display answers
        self.state = state
        self.port = port
        self.settings = settings
        self.on_change = on_change
        self.poll_soon = poll_soon
        self.version = 1
        self.rx_max = hb1_v2.DEFAULT_RX_MAX
        self.schedule = hb1_v2.V2Schedule()
        self.commands = CommandRunner(self.answer)
        self._frame_handlers: Dict[str, Callable[[Dict[str, str]], None]] = {
            "DEV": self._on_dev,
            "CFG": self._on_cfg,
            "NET": self._on_net,
            "CMD": self._on_cmd,
            "LAYOUT": self._on_layout,
        }

    def handle_line(self, line: str) -> None:
        if line.startswith("HB1|T=SHOT|"):
            # A screenshot's DATA lines are many and long: never logged one by one.
            parsed = parse_hb1_line(line)
            if parsed is not None:
                self._on_shot(parsed[1])
            return
        tap = self.tap_for()
        if tap is not None and tap.wants(line):
            tap.put(line)
            return
        logging.info("usb_rx: %s", line)
        if self.feed is not None:
            self.feed.rx(line)
        if (line.startswith("CMD=") or line.startswith("HB1|T=CMD|")) and self.sending_update():
            logging.warning("display command ignored while a firmware image is being sent: %s", line)
            return
        if line.startswith("ESP=BOOT"):
            self._on_boot()
        elif line.startswith("CMD="):
            self.run_command(line.split("=", 1)[1].strip())
        else:
            parsed = parse_hb1_line(line)
            if parsed is None:
                return
            frame_type, fields = parsed
            note_hb1_frame(frame_type, fields, self.state)
            handler = self._frame_handlers.get(frame_type)
            if handler is not None:
                handler(fields)
        self.on_change()

    def _on_shot(self, fields: Dict[str, str]) -> None:
        op = fields.get("OP", "")
        shot = self.shots.feed(fields)
        if shot is not None:
            logging.info("display screenshot %d: %s [%s], drawn in %d ms", shot.shot_id, shot.page,
                         ",".join(shot.layers), shot.draw_ms)
            if self.feed is not None:
                self.feed.shot(shot.as_dict())
        elif op in ("END", "ERR") and self.shots.error:
            logging.warning("display screenshot: %s", self.shots.error)
            if self.feed is not None:
                self.feed.note(self.shots.error)

    def request_shot(self) -> str:
        """Asks the display for a screenshot. Returns why not, or "" when asked."""
        caps = str((self.state.display_identity or {}).get("CAPS", "")).split(",")
        if self.version < 2 or "screenshot" not in caps:
            return "This display cannot send screenshots"
        if self.shots.busy():
            return "A screenshot is still arriving"
        self.port.write(hb1_v2.build_frame("SHOT", hb1_shot.request_fields(), self.state), flush=True)
        return ""

    def send_layout(self, text: str, number: int) -> str:
        """Sends a page layout (contracts/hb1/README.md, "Layouts"). Returns why not, or "" when sent; the display's
        answer arrives as its own T=LAYOUT frame."""
        caps = str((self.state.display_identity or {}).get("CAPS", "")).split(",")
        if self.version < 2 or "layout" not in caps:
            return "The display's firmware does not take layouts"
        try:
            parsed_layout = layout_mod.parse(text)
        except layout_mod.LayoutError as e:
            return f"Not sent: {e} ({e.code})"
        if len(parsed_layout.homes) > 1 and "homes" not in caps:
            return "The display's firmware takes one HOME page; update it first"
        lines = layout_mod.frames(text, number)
        for i, line in enumerate(lines):
            parsed = parse_hb1_line(line)
            assert parsed is not None
            self.port.write(hb1_v2.build_frame("LAYOUT", parsed[1], self.state), flush=i == len(lines) - 1)
        # Which PAGE_n views are workload lists follows this layout once the display takes it (_on_layout).
        self._sent_layouts[number] = text
        logging.info("display layout %d sent (%d bytes)", number, len(text.encode("utf-8")))
        return ""

    def _on_layout(self, fields: Dict[str, str]) -> None:
        answer = layout_mod.parse_answer(fields)
        if answer is None:
            return
        if answer["ok"]:
            logging.info("display took layout %s", answer["number"])
            text = self._sent_layouts.pop(answer["number"], None)
            if text is not None:
                self.state.layout_list_pages = layout_store.list_pages(text)
            self._sent_layouts.clear()
        else:
            logging.warning("display refused layout %s: %s %s", answer["number"], answer["code"], answer["message"])

    def _on_boot(self) -> None:
        note_display_boot(self.state)
        if self.version != 1:
            logging.info("display restarted; HB1 version 1 until it sends DEV")
        self.version = 1

    def _on_dev(self, fields: Dict[str, str]) -> None:
        self.state.display_identity = dict(fields)
        self.rx_max = hb1_v2.rx_max_of_dev(fields)
        version = 2 if hb1_v2.proto_of_dev(fields) >= 2 else 1
        if version != self.version:
            logging.info("display speaks HB1 version %d (FW=%s)", version, fields.get("FW", ""))
            self.version = version
            self.schedule.reset()
        self.on_dev_heard(dict(fields))

    def _on_cfg(self, fields: Dict[str, str]) -> None:
        self.state.display_settings = hb1_v2.settings_of_cfg(fields)

    def _on_net(self, fields: Dict[str, str]) -> None:
        net = hb1_v2.parse_net(fields)
        if net is None:
            return
        self.state.display_wifi = hb1_v2.net_as_dict(net)
        # The web page learns the display's Wi-Fi from ESP=WIFI lines in this log.
        logging.info("display wifi: %s", hb1_v2.esp_wifi_line(net))

    def _on_cmd(self, fields: Dict[str, str]) -> None:
        command = hb1_v2.parse_cmd(fields)
        if command is None:
            logging.warning("ignoring display command without an ID: %s", fields)
            return
        if command.error:
            self.answer(command.cmd_id, CommandOutcome(False, command.error))
            return
        self.run_command(command.legacy_form(), command.cmd_id)

    def run_command(self, cmd: str, cmd_id: Optional[int] = None) -> None:
        """Display sleep and wake change the link at once; everything else runs on a worker."""
        if cmd.strip().lower() in DISPLAY_STATE_COMMANDS:
            outcome = rt.run_display_command(cmd, self.state, self.settings, self.send_power_hello)
            if cmd.strip().lower() == "display_wake":
                self.schedule.reset()
                self.poll_soon()
            if cmd_id is not None:
                self.answer(cmd_id, outcome)
            return
        self.commands.submit(
            cmd_id, lambda: rt.run_display_command(cmd, self.state, self.settings, self.send_power_hello)
        )

    def send_power_hello(self, power_state: str) -> None:
        # A version 2 display decides the host's version from its last HELLO, so this one says PROTO=2 too.
        extra: Optional[Dict[str, Any]] = None
        if self.version >= 2:
            hello = hb1_v2.hello_fields({}, self.state, host_ip="")
            extra = {key: hello[key] for key in ("PROTO", "TIME", "TZ")}
        write_power_hello(lambda text: self.port.write(text, flush=True), self.state, power_state, extra)

    def answer(self, cmd_id: int, outcome: CommandOutcome) -> None:
        try:
            self.port.write(hb1_v2.build_ack_line(cmd_id, outcome.ok, outcome.message))
        except SERIAL_ERRORS as e:
            self.port.fail(e)
            return
        logging.info("display command %s answered: %s (%s)", cmd_id, "done" if outcome.ok else "not done", outcome.message)


@dataclass
class LinkConnection:
    port: LinkPort
    link: DisplayLink
    reader: LinkReader

    def close(self) -> None:
        self.reader.stop()
        self.port.close()


class FrameSender:
    """Sends frames from the latest snapshot. Version 1: one frame per tick in turn, as always. Version 2: whatever the
    schedule says is due. In both, the version 1 frame line, INTEGRATION_HEALTH and BROWSER_METRICS go to the log once
    per tick, as the web page reads them there.
    """

    def __init__(self, args: Any, state: RuntimeState, poller: Any) -> None:
        self.state = state
        self.poller = poller
        self.period = _tick_period(args)
        self.next_tick_at = 0.0
        self.next_probe_at = 0.0
        # The log's version 1 frames while the wire speaks version 2 use their own SEQ, so the wire's has no gaps.
        self.shadow_seq = 0
        self.shadow_index = 0
        self._work_cache: tuple[Any, Optional[Dict[str, str]]] = (None, None)

    def on_disconnect(self) -> None:
        self.next_probe_at = 0.0

    def tick(self, now: float, connection: Optional[LinkConnection]) -> None:
        snapshot = self.poller.latest()
        if snapshot is None:
            return
        if connection is not None and connection.link.version >= 2:
            self._send_v2(now, connection, snapshot)
            if now >= self.next_tick_at:
                self.next_tick_at = now + self.period
                self._log_shadow_v1(now, snapshot)
            return
        refresh = connection is not None and self.state.display_refresh_pending and not self.state.display_sleeping
        if now >= self.next_tick_at or refresh:
            self.next_tick_at = now + self.period
            self._send_v1(now, connection, snapshot)

    # ---- version 1 ----

    def _log_tick(self, now: float, line: str, snapshot: Snapshot, frames: tuple[str, ...]) -> None:
        logging.info("%s", line.strip())
        health_line = maybe_build_integration_health_line(self.state, now)
        if health_line:
            logging.info("%s", health_line)
        metrics = dict(snapshot.data.get("metric_snapshot") or {})
        browser_metrics_line = maybe_build_browser_metrics_line(self.state, metrics, frames, now)
        if browser_metrics_line:
            logging.info("%s", browser_metrics_line)

    def _next_v1_line(self, state: RuntimeState, snapshot: Snapshot) -> tuple[str, tuple[str, ...]]:
        # All three frames are built and one is sent, as the version 1 loop always did (SEQ moves by three).
        frames = build_usb_status_frames(dict(snapshot.data.get("metric_snapshot") or {}), state)
        line = frames[state.tx_frame_index % len(frames)]
        state.tx_frame_index = (state.tx_frame_index + 1) % len(frames)
        return line, frames

    def _send_v1(self, now: float, connection: Optional[LinkConnection], snapshot: Snapshot) -> None:
        line, frames = self._next_v1_line(self.state, snapshot)
        self._log_tick(now, line, snapshot, frames)
        if connection is None:
            return
        if should_write_usb_frame(line, self.state):
            self.next_probe_at = 0.0
            connection.port.write(line)
            if not self.state.display_sleeping:
                self.state.display_refresh_pending = False
        elif now >= self.next_probe_at:
            connection.port.probe()
            self.next_probe_at = now + SLEEP_SERIAL_PROBE_SECONDS

    def _log_shadow_v1(self, now: float, snapshot: Snapshot) -> None:
        shadow = copy.copy(self.state)
        shadow.hb1_seq = self.shadow_seq
        shadow.tx_frame_index = self.shadow_index
        line, frames = self._next_v1_line(shadow, snapshot)
        self.shadow_seq, self.shadow_index = shadow.hb1_seq, shadow.tx_frame_index
        self._log_tick(now, line, snapshot, frames)

    # ---- version 2 ----

    def _work_fields(self, snapshot: Snapshot, rx_max: int) -> Dict[str, str]:
        key = (snapshot.generation, rx_max)
        if self._work_cache[0] != key:
            status = snapshot.data.get("integration_status") or {}
            self._work_cache = (key, hb1_v2.work_fields_from_status(status, rx_max))
        return self._work_cache[1] or {}

    def _send_v2(self, now: float, connection: LinkConnection, snapshot: Snapshot) -> None:
        link = connection.link
        metrics = dict(snapshot.data.get("metric_snapshot") or {})
        hello = hb1_v2.hello_fields(metrics, self.state, host_ip=str(snapshot.data.get("host_ip") or ""), now=time.time())
        work = self._work_fields(snapshot, link.rx_max)
        keys = {"HELLO": hb1_v2.hello_change_key(hello), "WORK": hb1_v2.work_change_key(work)}
        due = link.schedule.due(now, sleeping=self.state.display_sleeping, keys=keys)
        for kind in due:
            if kind == "SYS":
                unknown = hb1_v2.unknown_host_metrics(snapshot.data.get("integration_status") or {})
                fields: Dict[str, Any] = hb1_v2.sys_fields(metrics, unknown)
            else:
                fields = hello if kind == "HELLO" else work
            line = hb1_v2.build_frame(kind, fields, self.state)
            connection.port.write(line)
            logging.debug("usb_tx: %s", line.strip())
            link.schedule.sent(kind, now, keys.get(kind))
        if due and not self.state.display_sleeping:
            self.state.display_refresh_pending = False


class AgentLoop:
    """Keeps the serial connection open (reconnecting as before), runs the poller, and sends on every tick."""

    def __init__(self, args: Any, agent_lock: Any) -> None:
        self.args = args
        self.agent_lock = agent_lock
        self.state = RuntimeState()
        self.debug_mode = rt.serial_io_bypassed(getattr(args, "serial_port", None))
        self.kick = threading.Event()
        self.poller = SnapshotPoller(args, self.state)
        self.sender = FrameSender(args, self.state, self.poller)
        self.settings = rt.display_command_settings(args)
        self.connection: Optional[LinkConnection] = None
        # The web page's display panel (display_feed.py): only when the web UI started this agent and reads its log.
        self.feed: Optional[FeedWriter] = FeedWriter() if getattr(args, "display_feed", False) else None
        self.commands: Optional[CommandReader] = CommandReader().start() if self.feed is not None else None
        self.last_port: Optional[str] = None
        self.next_serial_retry_at = 0.0
        # The Firmware tab's jobs (display_jobs.py): one update and one crash record read at a time.
        self.update_job: Optional[display_jobs.UpdateJob] = None
        self.core_job: Optional[display_jobs.CoreJob] = None
        # Which PAGE_n views are workload lists, from the last layout the web UI sent (it may predate this agent).
        layout_file = getattr(args, "layout_file", None)
        if layout_file:
            self.state.layout_list_pages = layout_store.list_pages(layout_store.LayoutStore(layout_file).sent_text())

    def run(self) -> int:
        if self.debug_mode:
            logging.info("serial link disabled by configuration (serial bypass mode)")
        self.poller.start()
        try:
            while True:
                # Sending is timed on the monotonic clock: a wall clock stepped back by NTP must not stop the frames.
                now = time.monotonic()
                # Started by the web UI, whose end closes our standard input: end too, rather than keep the port and
                # keep obeying the display's commands with nobody to stop us.
                if self.commands is not None and self.commands.closed.is_set():
                    logging.info("the web UI is gone (standard input closed); stopping the agent")
                    return 0
                if self.connection is None and not self.debug_mode and now >= self.next_serial_retry_at:
                    self._connect(now)
                self._tick(now)
                self._run_commands()
                # A display line that changes the link (wake, DEV, VIEW) ends the wait early.
                self.kick.wait(SEND_TICK_S)
                self.kick.clear()
        finally:
            self.poller.stop()
            if self.connection is not None:
                self.connection.close()

    def _connect(self, now: float) -> None:
        """Tries to open the port once; on any failure tries again later (another agent holding the port may go)."""
        ser, self.last_port = rt.try_open_serial_once(self.args.serial_port, self.args.baud, last_port=self.last_port)
        if ser is None:
            self.next_serial_retry_at = now + SERIAL_RETRY_SECONDS
            return
        try:
            self.agent_lock = rt.refresh_agent_process_lock(self.agent_lock, self.last_port or self.args.serial_port)
        except (RuntimeError, OSError) as e:
            logging.error("%s; trying again in %d s", e, LOCKED_PORT_RETRY_S)
            try:
                ser.close()
            except Exception:
                pass
            self.next_serial_retry_at = now + LOCKED_PORT_RETRY_S
            return
        # Re-arm the HB1 handshake on every reconnect so the display does not keep pre-reconnect state; a new
        # connection speaks version 1 until the display sends DEV.
        rearm_hb1_link(self.state)
        self.connection = self._open_connection(ser)
        # A display that did not restart sends DEV only when asked, and without DEV the link stays at version 1
        # (no layouts, no answers to commands): ask on every new connection. An ESPHome display ignores the frame.
        try:
            self.connection.port.write(hb1_v2.build_frame("GET", {"WHAT": "DEV"}, self.state))
        except SERIAL_ERRORS as e:
            self.connection.port.fail(e)

    def _run_commands(self) -> None:
        if self.commands is None or self.feed is None:
            return
        for cmd in self.commands.drain():
            word, _, rest = cmd.partition(" ")
            if word in ("update", "core", "set", "wifi", "wake", "get"):
                self._display_job(word, rest.strip())
            elif self._update_running():
                why = "A firmware update is running; try again once it is done"
                (self.feed.layout_note if word == "layout" else self.feed.note)(why)
            elif cmd.startswith("layout"):
                self._send_layout(cmd[len("layout"):].strip())
            elif cmd == "shot":
                why = "The display is not connected" if self.connection is None else ""
                if not why:
                    try:
                        why = self.connection.link.request_shot()
                    except SERIAL_ERRORS as e:
                        self.connection.port.fail(e)
                        why = "The display is not connected"
                if why:
                    self.feed.note(why)

    # ---- the Firmware tab (display_jobs.py) ----

    def _update_running(self) -> bool:
        return self.update_job is not None and not self.update_job.finished

    def _sending_update(self) -> bool:
        return self.update_job is not None and self.update_job.sending

    def _tap(self) -> Optional[display_jobs.LineTap]:
        for job in (self.update_job, self.core_job):
            if job is not None and job.tap is not None:
                return job.tap
        return None

    def _dev_heard(self, fields: Dict[str, str]) -> None:
        if self.update_job is not None:
            self.update_job.on_dev(fields)

    def _frame(self, frame_type: str, **fields: Any) -> str:
        return hb1_v2.build_frame(frame_type, fields, self.state)

    def _display_job(self, word: str, rest: str) -> None:
        assert self.feed is not None
        job_name = word if word in ("update", "core") else "display"
        why = self._display_job_refusal(word)
        if not why:
            assert self.connection is not None
            port = self.connection.port
            dev = dict(self.state.display_identity or {})
            try:
                why = self._start_display_job(word, rest, port, dev)
            except SERIAL_ERRORS as e:
                port.fail(e)
                why = "The display is not connected"
        if why:
            self.feed.fw(job_name, "failed", why)

    def _display_job_refusal(self, word: str) -> str:
        if self.connection is None:
            return "The display is not connected"
        if self._update_running():
            return "A firmware update is running"
        dev = self.state.display_identity or {}
        caps = display_jobs.caps_of(dev)
        if self.connection.link.version < 2 or not dev:
            return "This display runs the ESPHome firmware: it takes telemetry only"
        need = {"update": "update", "core": "coredump", "set": "settings", "wake": "settings", "wifi": "wifi"}.get(word)
        if need and need not in caps:
            return f"This display's firmware ({dev.get('FW', '?')}) cannot do that"
        if word == "update" and dev.get("IMG") == "pending":
            return "The display's firmware has not confirmed itself yet; try again in a minute"
        if word == "core" and self.core_job is not None and not self.core_job.finished:
            return "The crash record is still being read"
        return ""

    def _start_display_job(self, word: str, rest: str, port: LinkPort, dev: Dict[str, str]) -> str:
        assert self.feed is not None
        if word == "update":
            image, why = display_jobs.load_image(rest)
            if image is None:
                return why
            if display_jobs.fw.image_build_id(image) == dev.get("BUILD"):
                return "The display already runs this build"
            self.update_job = display_jobs.UpdateJob(image, dev, self.feed.fw)
            self.update_job.start(port.write, self._frame)
            return ""
        if word == "core":
            if not rest:
                return "No folder given for the crash record"
            self.core_job = display_jobs.CoreJob(Path(rest), dev, self.feed.fw)
            self.core_job.start(port.write, self._frame)
            return ""
        if word == "set":
            fields, why = display_jobs.settings_frame(rest)
        elif word == "wifi":
            fields, why = display_jobs.wifi_frame(rest)
        elif word == "get":
            what = rest.upper()
            fields, why = ({"WHAT": what}, "") if what in ("DEV", "CFG") else (None, "Only DEV or CFG can be asked")
        else:
            fields, why = {}, ""
        if fields is None:
            return why
        frame_type = {"set": "SET", "wifi": "WIFI", "get": "GET", "wake": "WAKE"}[word]
        port.write(self._frame(frame_type, **fields), flush=True)
        self.feed.fw("display", "sent", {"set": "Settings sent", "wifi": "Wi-Fi network sent", "wake": "Wake sent",
                                         "get": f"Asked for {rest.upper()}"}[word])
        return ""

    def _send_layout(self, rest: str) -> None:
        assert self.feed is not None
        parsed = layout_store.parse_agent_command(rest)
        if parsed is None:
            self.feed.layout_note("The agent could not read the layout it was given")
            return
        number, text = parsed
        why = "The display is not connected" if self.connection is None else ""
        if not why:
            try:
                why = self.connection.link.send_layout(text, number)
            except SERIAL_ERRORS as e:
                self.connection.port.fail(e)
                why = "The display is not connected"
        self.feed.layout_note(why or f"Sent layout {number}")

    def _open_connection(self, ser: Any) -> LinkConnection:
        port = LinkPort(ser, on_write=self.feed.tx if self.feed is not None else None)
        link = DisplayLink(self.state, port, self.settings, on_change=self.kick.set, poll_soon=self.poller.poll_soon,
                           feed=self.feed, tap_for=self._tap, on_dev_heard=self._dev_heard,
                           sending_update=self._sending_update)
        reader = LinkReader(port, link.handle_line)
        reader.start()
        return LinkConnection(port, link, reader)

    def _tick(self, now: float) -> None:
        if self.update_job is not None:
            self.update_job.tick()
        try:
            # While an image is sent nothing else goes to the display; once it restarts, the usual frames (HELLO with
            # DEVBOOT among them) are what lets the new image confirm itself.
            if not self._sending_update():
                self.sender.tick(now, self.connection)
        except SERIAL_ERRORS as e:
            if self.connection is not None:
                self.connection.port.fail(e)
        except Exception as e:
            logging.warning("%s", e)
        if self.connection is not None and self.connection.port.failed.is_set():
            self._drop_connection(self.connection.port.error)

    def _drop_connection(self, error: Optional[BaseException]) -> None:
        # The same words as before for a read or write failure: the web page marks the link down on them.
        logging.warning("serial write failed (%s), reconnecting...", error)
        assert self.connection is not None
        self.connection.close()
        self.connection = None
        self.next_serial_retry_at = time.monotonic() + SERIAL_RETRY_SECONDS
        self.sender.on_disconnect()


__all__ = [
    "AgentLoop",
    "CommandRunner",
    "DisplayLink",
    "FrameSender",
    "LinkConnection",
    "LinkPort",
    "LinkReader",
    "Snapshot",
    "SnapshotPoller",
]
