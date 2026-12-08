"""The machinery every source runs on: a hard-timeout subprocess helper, the rate helper, the latest-values store and
the runner that gives each source its own thread, interval, backoff and staleness.

A source never blocks another or the link: the sender reads the store, which only ever holds finished samples.
"""

from __future__ import annotations

import logging
import os
import signal
import subprocess
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, Optional, Sequence

from .model import Detection, Sample

monotonic = time.monotonic


# ---- subprocesses ----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: str
    stderr: str


class CommandTimeout(RuntimeError):
    pass


# Children killed at their timeout that did not go (a smartctl stuck in the kernel on a failing disk cannot be
# killed until the disk lets go). While one is alive the same command is not started again, so they do not pile up.
_STUCK: Dict[tuple[str, ...], subprocess.Popen] = {}
_STUCK_LOCK = threading.Lock()


def run_command(argv: Sequence[str], timeout: float) -> CommandResult:
    """Runs argv and returns its output; past timeout the whole process group is killed and CommandTimeout raised.

    subprocess.run's own timeout kills only the child, so a smartctl or virsh that started helpers could leave them
    behind; here the child gets its own session and the group goes.
    """
    key = tuple(str(a) for a in argv)
    with _STUCK_LOCK:
        stuck = _STUCK.get(key)
        if stuck is not None:
            if stuck.poll() is None:
                raise CommandTimeout(f"{os.path.basename(key[0])} from an earlier read has not ended yet")
            del _STUCK[key]
    proc = subprocess.Popen(
        list(argv),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        stdin=subprocess.DEVNULL,
        text=True,
        start_new_session=(os.name != "nt"),
    )
    try:
        out, err = proc.communicate(timeout=max(0.1, float(timeout)))
    except subprocess.TimeoutExpired:
        _kill_group(proc)
        try:
            proc.communicate(timeout=1.0)
        except Exception:
            pass
        if proc.poll() is None:
            with _STUCK_LOCK:
                _STUCK[key] = proc
        raise CommandTimeout(f"{os.path.basename(str(argv[0]))} took longer than {float(timeout):g} s")
    return CommandResult(proc.returncode, out or "", err or "")


def _kill_group(proc: subprocess.Popen) -> None:
    try:
        if os.name != "nt":
            os.killpg(proc.pid, signal.SIGKILL)
        else:  # pragma: no cover
            proc.kill()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


# ---- rates -----------------------------------------------------------------------------------------------------


class RateTracker:
    """Per-second rates from growing counters, keyed by what is counted (an interface, a disk).

    Monotonic time only. The first reading of a key, a change of key, or a counter that went backwards (a reset or a
    wrap) gives None and starts again from that reading, so a switch of interface never shows a jump.
    """

    def __init__(self) -> None:
        self._key: Any = None
        self._values: Optional[tuple[float, ...]] = None
        self._ts = 0.0

    def update(self, key: Any, values: Sequence[float], ts: float) -> Optional[tuple[float, ...]]:
        values_t = tuple(float(v) for v in values)
        previous, prev_ts, prev_key = self._values, self._ts, self._key
        self._key, self._values, self._ts = key, values_t, ts
        if previous is None or prev_key != key or len(previous) != len(values_t):
            return None
        dt = ts - prev_ts
        if dt <= 0.0:
            # Asked twice at the same moment: keep the earlier reading as the base.
            self._values, self._ts = previous, prev_ts
            return None
        deltas = [now - before for now, before in zip(values_t, previous)]
        if any(d < 0.0 for d in deltas):
            return None
        return tuple(d / dt for d in deltas)

    def deltas(self, key: Any, values: Sequence[float]) -> Optional[tuple[float, ...]]:
        """Plain differences since the last reading of the same key (for CPU time, where time itself cancels out)."""
        values_t = tuple(float(v) for v in values)
        previous, prev_key = self._values, self._key
        self._key, self._values = key, values_t
        if previous is None or prev_key != key or len(previous) != len(values_t):
            return None
        out = tuple(now - before for now, before in zip(values_t, previous))
        return None if any(d < 0.0 for d in out) else out


# ---- sources and the store ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ViewState:
    page: str = ""  # the display's current page, upper case
    sleeping: bool = False


class Source:
    """One reading from one place. Subclasses set key and source_id and implement detect() and sample().

    sample() returns the value, or None when there is nothing to report; it raises when the read failed (the message
    goes to the health report). It may be slow: it runs on the source's own thread, and subprocesses go through
    run_command with self.timeout.
    """

    key: str = ""
    source_id: str = ""
    interval: float = 1.0
    timeout: float = 2.0
    max_backoff: float = 6.0  # failures stretch the interval up to this many times
    # Set on a fallback: it samples only while this says the preferred source is not answering.
    fallback_while: Optional[Callable[[], bool]] = None

    def detect(self) -> Detection:
        return Detection(self.key, self.source_id, True, "")

    def sample(self) -> Any:  # pragma: no cover - abstract
        raise NotImplementedError

    def enabled(self) -> bool:
        """False pauses sampling (a fallback while the preferred source works, or polling turned off)."""
        return self.fallback_while() if self.fallback_while is not None else True

    def next_interval(self, view: ViewState, failures: int) -> float:
        """Seconds until the next sample; 0 or less means never again (until poll_soon)."""
        base = float(self.interval)
        if base <= 0.0 or failures <= 0:
            return base
        return min(base * (2 ** failures), base * max(1.0, self.max_backoff))

    @property
    def stale_after(self) -> float:
        """A value older than this is reported as unknown: the source has stopped answering."""
        return max(3.0 * float(self.interval), float(self.interval) + float(self.timeout) + 2.0, 5.0)

    def close(self) -> None:
        pass


@dataclass
class SourceStatus:
    detection: Detection
    last_ok_ts: Optional[float] = None
    last_error: Optional[str] = None
    last_error_ts: Optional[float] = None
    failures: int = 0
    running_since: Optional[float] = None  # set while a sample is in progress

    def as_dict(self, now: float) -> dict[str, Any]:
        # No ages here: this goes into the health line, which is logged again only when it changes.
        row = self.detection.as_dict()
        row["error"] = self.last_error
        row["failures"] = self.failures
        row["busy"] = self.running_since is not None and now - self.running_since > 5.0
        return row


class LatestValues:
    """The newest sample of each reading, under one lock. Readers get None for a value past its source's age limit."""

    def __init__(self, clock: Callable[[], float] = monotonic) -> None:
        self._lock = threading.Lock()
        self._samples: Dict[str, Sample] = {}
        self._limits: Dict[str, float] = {}
        self._clock = clock

    def put(self, key: str, sample: Sample, stale_after: Optional[float] = None) -> None:
        with self._lock:
            self._samples[key] = sample
            if stale_after is not None:
                self._limits[key] = float(stale_after)

    def sample(self, key: str) -> Optional[Sample]:
        with self._lock:
            return self._samples.get(key)

    def fresh(self, key: str) -> Optional[Sample]:
        """The sample if it is recent enough to show, else None."""
        with self._lock:
            sample = self._samples.get(key)
            limit = self._limits.get(key)
        if sample is None:
            return None
        if limit is not None and self._clock() - sample.ts > limit:
            return None
        return sample

    def value(self, key: str) -> Any:
        sample = self.fresh(key)
        return None if sample is None else sample.value

    def keys(self) -> list[str]:
        with self._lock:
            return list(self._samples)


class Telemetry:
    """The sources chosen for this host, each sampled on its own thread into one LatestValues store."""

    def __init__(
        self,
        sources: Iterable[Source],
        *,
        rejected: Iterable[Detection] = (),
        view: Callable[[], ViewState] = ViewState,
        provider: str = "",
        clock: Callable[[], float] = monotonic,
        unraid_ok: Optional[Callable[[], bool]] = None,
        on_stop: Iterable[Callable[[], None]] = (),
    ) -> None:
        self.sources = list(sources)
        # On Unraid with the API on: whether its answers are current (the integrations then prefer them).
        self.unraid_ok = unraid_ok
        self._on_stop = list(on_stop)
        self.rejected = list(rejected)
        self.provider = provider
        self.store = LatestValues(clock)
        self.view = view
        self.clock = clock
        self._status: Dict[str, SourceStatus] = {}
        self._status_lock = threading.Lock()
        self._wake: Dict[str, threading.Event] = {}
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        for source in self.sources:
            try:
                detection = source.detect()
            except Exception as exc:
                detection = Detection(source.key, source.source_id, False, f"detection failed: {exc}")
            self._status[source.key] = SourceStatus(detection)
            self._wake[source.key] = threading.Event()

    # ---- what readers use ----

    def value(self, key: str) -> Any:
        return self.store.value(key)

    def detection(self, key: str) -> Optional[Detection]:
        status = self._status.get(key)
        return status.detection if status else None

    def source_of(self, key: str) -> Optional[Source]:
        return next((s for s in self.sources if s.key == key), None)

    def report(self) -> list[dict[str, Any]]:
        """Every reading: the source chosen and its health, then the candidates turned down and why."""
        now = self.clock()
        with self._status_lock:
            rows = [status.as_dict(now) for status in self._status.values()]
        rows += [dict(d.as_dict(), rejected=True) for d in self.rejected]
        return rows

    def log_report(self) -> None:
        for source in self.sources:
            d = self._status[source.key].detection
            logging.info(
                "telemetry: %s <- %s%s", d.key, d.source_id if d.found else "nothing", f" ({d.detail})" if d.detail else ""
            )
        for d in self.rejected:
            logging.info("telemetry: %s not from %s (%s)", d.key, d.source_id, d.detail)

    # ---- running ----

    def run_once(self, keys: Optional[Iterable[str]] = None) -> None:
        """Samples the sources now on the calling thread (tests, and a first fill before the threads start)."""
        wanted = None if keys is None else set(keys)
        for source in self.sources:
            if wanted is None or source.key in wanted:
                if source.enabled():
                    self._sample(source)

    def start(self) -> None:
        for source in self.sources:
            thread = threading.Thread(target=self._loop, args=(source,), name=f"tm-{source.key}", daemon=True)
            self._threads.append(thread)
            thread.start()

    def stop(self) -> None:
        self._stop.set()
        for event in self._wake.values():
            event.set()
        for close in [s.close for s in self.sources] + self._on_stop:
            try:
                close()
            except Exception:
                pass

    def poll_soon(self, keys: Optional[Iterable[str]] = None) -> None:
        """Samples the given readings (all when None) at once instead of at their next interval."""
        for key, event in self._wake.items():
            if keys is None or key in set(keys):
                event.set()

    def _sample(self, source: Source) -> None:
        status = self._status[source.key]
        started = self.clock()
        with self._status_lock:
            status.running_since = started
        value: Any = None
        error: Optional[str] = None
        try:
            value = source.sample()
        except Exception as exc:
            error = str(exc).strip()[:200] or exc.__class__.__name__
        now = self.clock()
        self.store.put(source.key, Sample(value, now, source.source_id, error), source.stale_after)
        with self._status_lock:
            status.running_since = None
            if error is None:
                status.last_ok_ts = now
                status.last_error = None
                status.failures = 0
            else:
                if status.failures == 0:
                    logging.warning("telemetry: %s from %s failed (%s)", source.key, source.source_id, error)
                status.last_error = error
                status.last_error_ts = now
                status.failures += 1

    def failures(self, key: str) -> int:
        with self._status_lock:
            status = self._status.get(key)
            return status.failures if status else 0

    def _loop(self, source: Source) -> None:
        wake = self._wake[source.key]
        last = None
        while not self._stop.is_set():
            if last is None or wake.is_set():
                wake.clear()
                if source.enabled():
                    self._sample(source)
                last = self.clock()
                continue
            # The interval is looked at again every half second, so a page change (Docker on screen) or the
            # display going to sleep takes effect without waiting out the old interval.
            interval = source.next_interval(self.view(), self.failures(source.key))
            if interval > 0.0 and self.clock() - last >= interval:
                if source.enabled():
                    self._sample(source)
                last = self.clock()
                continue
            wake.wait(0.5 if interval > 0.0 else 5.0)


__all__ = [
    "CommandResult",
    "CommandTimeout",
    "LatestValues",
    "RateTracker",
    "Source",
    "SourceStatus",
    "Telemetry",
    "ViewState",
    "monotonic",
    "run_command",
]
