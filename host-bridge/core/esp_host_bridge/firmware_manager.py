"""The web UI's half of the Firmware tab: the release images kept for installing, the crash records saved, and
recovery with esptool (the agent's half, over the USB link, is display_jobs.py).

Everything lives in a "firmware" folder beside the config:
  releases/<version>-<build>/   host_key.bin, and for recovery the rest of an archived build (bootloader.bin,
                                partition-table.bin, ota_data_initial.bin, SHA256SUMS; firmware/app/elf-archive)
  crash/                        core-<FW>-<BUILD>-<sha>.bin and .json, written by the agent

A release comes in as the app image alone (.bin: it can be installed) or as a .zip of an archived build (installed or
used to recover). Recovery stops the agent (it holds the port), checks the archive and the display's partition table,
writes with esptool over the cable (no button: the chip's USB-Serial-JTAG resets into its ROM loader), and starts the
agent again.
"""

from __future__ import annotations

import importlib.util
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from . import firmware_usb as fw

APP_IMAGE = "host_key.bin"
ARCHIVE_FILES = ("SHA256SUMS", "bootloader.bin", "partition-table.bin", "ota_data_initial.bin", APP_IMAGE)
MAX_UPLOAD = 64 * 1024 * 1024
_RELEASE_ID = re.compile(r"^[0-9A-Za-z.+_-]{1,64}-[0-9a-f]{16}$")


class FirmwareError(ValueError):
    pass


def esptool_command() -> Optional[List[str]]:
    """How to run esptool here: the module in this Python, else an esptool on the PATH; None when there is none."""
    if importlib.util.find_spec("esptool") is not None:
        return [sys.executable, "-m", "esptool"]
    for name in ("esptool", "esptool.py"):
        found = shutil.which(name)
        if found:
            return [found]
    return None


class FirmwareStore:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.releases = self.root / "releases"
        self.crash = self.root / "crash"

    # ---- releases ----

    def add(self, filename: str, data: bytes) -> Dict[str, Any]:
        """Keeps an uploaded release (.bin or .zip); returns its summary. Raises FirmwareError when it is not one."""
        if len(data) > MAX_UPLOAD:
            raise FirmwareError("The file is too big")
        files: Dict[str, bytes] = {}
        if data[:2] == b"PK" or filename.lower().endswith(".zip"):
            try:
                with zipfile.ZipFile(io.BytesIO(data)) as z:
                    for item in z.infolist():
                        name = item.filename.rsplit("/", 1)[-1]
                        if name in ARCHIVE_FILES and not item.is_dir() and item.file_size <= 16 * 1024 * 1024:
                            files[name] = z.read(item)
            except zipfile.BadZipFile:
                raise FirmwareError("The zip file could not be read") from None
            if APP_IMAGE not in files:
                raise FirmwareError(f"The zip holds no {APP_IMAGE}")
        else:
            files[APP_IMAGE] = data
        info = fw.image_info(files[APP_IMAGE])
        if not info.get("ok"):
            raise FirmwareError(str(info.get("error")))
        release_id = f"{_clean(info['version'])}-{info['build']}"
        target = self.releases / release_id
        with tempfile.TemporaryDirectory(dir=self._ensure(self.releases)) as tmp:
            for name, content in files.items():
                (Path(tmp) / name).write_bytes(content)
            if len(files) > 1:
                try:
                    fw.check_archive(Path(tmp))
                except ValueError as e:
                    raise FirmwareError(f"The archive does not check out: {Path(str(e).split(' ')[0]).name} "
                                        "is missing or does not match SHA256SUMS") from None
            if target.exists():
                shutil.rmtree(target)
            Path(tmp).rename(target)
            Path(tmp).mkdir()   # TemporaryDirectory removes it on the way out
        return self.summary(release_id)

    def summary(self, release_id: str) -> Dict[str, Any]:
        path = self.path(release_id)
        info = fw.image_info((path / APP_IMAGE).read_bytes())
        recoverable = True
        try:
            fw.check_archive(path)
        except ValueError:
            recoverable = False
        return {"id": release_id, "version": info.get("version", ""), "build": info.get("build", ""),
                "size": info.get("size", 0), "date": f"{info.get('date', '')} {info.get('time', '')}".strip(),
                "idf": info.get("idf", ""), "recoverable": recoverable,
                "added": int((path / APP_IMAGE).stat().st_mtime)}

    def list(self) -> List[Dict[str, Any]]:
        out = []
        if self.releases.is_dir():
            for path in self.releases.iterdir():
                if _RELEASE_ID.match(path.name) and (path / APP_IMAGE).is_file():
                    try:
                        out.append(self.summary(path.name))
                    except (OSError, FirmwareError):
                        continue
        return sorted(out, key=lambda r: r["added"], reverse=True)

    def path(self, release_id: str) -> Path:
        if not _RELEASE_ID.match(str(release_id or "")):
            raise FirmwareError("No such release")
        path = self.releases / release_id
        if not (path / APP_IMAGE).is_file():
            raise FirmwareError("No such release")
        return path

    def image_path(self, release_id: str) -> Path:
        return self.path(release_id) / APP_IMAGE

    def delete(self, release_id: str) -> None:
        shutil.rmtree(self.path(release_id))

    # ---- crash records ----

    def crash_dir(self) -> Path:
        return self._ensure(self.crash)

    def crash_records(self) -> List[Dict[str, Any]]:
        out = []
        if self.crash.is_dir():
            for meta_path in sorted(self.crash.glob("core-*.json"), reverse=True):
                try:
                    meta = json.loads(meta_path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if (meta_path.with_suffix(".bin")).is_file():
                    out.append({**meta, "file": meta_path.with_suffix(".bin").name})
        return sorted(out, key=lambda r: r.get("saved_at", 0), reverse=True)

    def crash_file(self, name: str) -> Path:
        path = self.crash / str(name or "")
        if not re.match(r"^core-[0-9A-Za-z._-]+\.bin$", str(name or "")) or not path.is_file():
            raise FirmwareError("No such crash record")
        return path

    @staticmethod
    def _ensure(path: Path) -> Path:
        path.mkdir(parents=True, exist_ok=True)
        return path


def _clean(text: str) -> str:
    return "".join(c for c in str(text) if c.isalnum() or c in ".+_-")[:64] or "unknown"


# ---- Recovery ---------------------------------------------------------------------------------------------------------

class Recovery:
    """One recovery at a time, on its own thread; status() for the page."""

    def __init__(self, run: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> None:
        self._run = run
        self._lock = threading.Lock()
        self._state: Dict[str, Any] = {}
        self._thread: Optional[threading.Thread] = None

    def status(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self._state)

    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, build_dir: Path, port: str, erase_settings: bool, stop_agent: Callable[[], Any],
              start_agent: Callable[[], Any], first_install: bool = False) -> None:
        if self.running():
            raise FirmwareError("A recovery is already running")
        esptool = esptool_command()
        if esptool is None:
            raise FirmwareError("esptool is not installed here (pip install esptool)")
        if not port:
            raise FirmwareError("No serial port is set or in use: choose the display's port in Setup first")
        try:
            fw.check_archive(build_dir, with_bootloader=first_install)
        except ValueError as e:
            raise FirmwareError(f"This release cannot be written by esptool: {e}") from None
        kind = "first" if first_install else "recover"
        self._set(phase="running", kind=kind, text="Stopping Host Bridge's agent", log=[], started=time.time())
        self._thread = threading.Thread(target=self._work, name="hb-recover", daemon=True,
                                        args=(esptool, build_dir, port, erase_settings, stop_agent, start_agent,
                                              first_install))
        self._thread.start()

    def _set(self, **fields: Any) -> None:
        with self._lock:
            if "log" in fields:
                self._state = {}
            self._state.update(fields)

    def _say(self, text: str) -> None:
        with self._lock:
            self._state["text"] = text
            self._state.setdefault("log", []).append(text)

    def _esptool(self, cmd: List[str]) -> subprocess.CompletedProcess:
        done = self._run(cmd, capture_output=True, text=True, timeout=180)
        tail = ((done.stdout or "") + (done.stderr or "")).strip().splitlines()[-6:]
        with self._lock:
            self._state.setdefault("log", []).extend(tail)
        return done

    def _work(self, esptool: List[str], build_dir: Path, port: str, erase_settings: bool,
              stop_agent: Callable[[], Any], start_agent: Callable[[], Any], first_install: bool = False) -> None:
        ok, message = False, ""
        try:
            stop_agent()
            time.sleep(1.0)
            with tempfile.TemporaryDirectory() as tmp:
                table = Path(tmp) / "table.bin"
                self._say("Reading the display's partition table")
                done = self._esptool(fw.read_table_command(esptool, port, table))
                if done.returncode != 0 or not table.is_file():
                    raise FirmwareError("esptool could not reach the display (is it plugged in, on this port?)")
                same = fw.same_partition_table((build_dir / "partition-table.bin").read_bytes(), table.read_bytes())
                if first_install == same:
                    self._esptool(fw.reset_command(esptool, port))
                if first_install and same:
                    raise FirmwareError("This display already runs Host Key firmware: nothing written (use Install "
                                        "or Recovery)")
                if not first_install and not same:
                    raise FirmwareError("This release's partition table differs from the display's: nothing written "
                                        "(an ESPHome display, or another board?)")
            if first_install:
                steps = ("Erasing ESPHome's settings", "Erasing the crash record area", "Writing the firmware")
                for text, cmd in zip(steps, fw.first_install_commands(esptool, port, build_dir)):
                    self._say(text)
                    if self._esptool(cmd).returncode != 0:
                        raise FirmwareError(f"esptool failed: {text.lower()}")
                ok, message = True, ("Written; the display restarts into Host Key firmware. If Setup names the old "
                                     "ESPHome port, clear it so Host Bridge finds the display")
            else:
                if erase_settings:
                    self._say("Erasing the display's settings")
                    if self._esptool(fw.erase_settings_command(esptool, port)).returncode != 0:
                        raise FirmwareError("esptool could not erase the settings")
                self._say("Writing the firmware")
                if self._esptool(fw.recovery_command(esptool, port, build_dir)).returncode != 0:
                    raise FirmwareError("esptool could not write the firmware")
                ok, message = True, "Written; the display restarts into it"
        except FirmwareError as e:
            message = str(e)
        except Exception as e:  # noqa: BLE001
            message = f"Recovery stopped: {e}"
        finally:
            try:
                start_agent()
            except Exception:  # noqa: BLE001
                pass
        self._say(message)
        self._set(phase="done" if ok else "failed", text=message, finished=time.time())
