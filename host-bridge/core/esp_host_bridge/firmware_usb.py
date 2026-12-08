"""Firmware over the USB cable for the ESP-IDF display (contracts/hb1/README.md, "The update exchange", "Crash
records"): sending a new image, reading the crash record, and recovering a display whose firmware does not run.

Plain Python with no Host Bridge imports, so the bench tool (firmware/app/tools/hb1_bench.py) loads it on its own and
the step 7 firmware manager uses the same code. The link is any object with write_line(text) and read_line(timeout)
returning one received line (without its newline) or None. While an update runs, nothing else may be sent to the
display: its receive buffer holds WIN frames and no more.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import time
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Protocol

WINDOW = 8              # DATA frames in flight at most from this side; the display's READY WIN may say fewer
ACK_WAIT_S = 5.0        # no answer for this long: what is in flight is taken as lost; send again from what it has
NO_PROGRESS_S = 30.0    # no new byte taken for this long: give up (the display drops it after 15 s of silence)
MAX_REWINDS = 5         # the same offset refused this many times: give up
END_WAIT_S = 30.0       # the display checks the image and reads the slot back before it answers END
APP_BUILD_OFFSET = 0xB0 # the image's app description holds its ELF's SHA-256 here; DEV's BUILD is its first 8 bytes

# Where each file of an archived build goes in flash (firmware/app/partitions.csv). Recovery writes the partition
# table, otadata reset to "boot ota_0" and the app in ota_0; the bootloader only when asked (the update path never
# changes it, so it stays what the display has). NVS (settings, the layout) and the core dump are left alone unless
# erase_settings asks for NVS.
BOOTLOADER = (0x0, "bootloader.bin")
RECOVERY_LAYOUT = (
    (0x8000, "partition-table.bin"),
    (0x9000, "ota_data_initial.bin"),
    (0x20000, "host_key.bin"),
)
PARTITION_TABLE_ADDR = 0x8000
PARTITION_TABLE_LEN = 0xC00
NVS_REGION = (0xC000, 0x14000)
COREDUMP_REGION = (0xE20000, 0x40000)


class Link(Protocol):
    def write_line(self, text: str) -> None: ...
    def read_line(self, timeout: float) -> Optional[str]: ...


class UpdateError(RuntimeError):
    """The display refused (code from its ERR), sent something it should not, or stopped answering."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass
class UpdateResult:
    slot: str
    seconds: float
    resends: int
    window: int = 1   # frames that were in flight at most


def image_build_id(image: bytes) -> str:
    """The BUILD a display running this image reports in DEV (16 hex digits), "" when the image is too short."""
    part = image[APP_BUILD_OFFSET:APP_BUILD_OFFSET + 8]
    return part.hex() if len(part) == 8 else ""


PROJECT_NAME = "host_key"   # the image's app description names this project; the display refuses others (PROJECT)


def image_info(image: bytes) -> dict:
    """What an app image says about itself (its esp_app_desc_t at 0x20): ok, version, project, idf, date, build;
    or ok False and why it is not this display's firmware."""
    def text(start: int, length: int) -> str:
        return image[start:start + length].split(b"\0", 1)[0].decode("ascii", errors="replace")

    if len(image) < 0x100 or image[0] != 0xE9:
        return {"ok": False, "error": "Not an ESP32 app image"}
    if image[0x20:0x24] != bytes.fromhex("3254cdab"):
        return {"ok": False, "error": "The image has no app description"}
    info = {"ok": True, "version": text(0x30, 32), "project": text(0x50, 32), "time": text(0x70, 16),
            "date": text(0x80, 16), "idf": text(0x90, 32), "build": image_build_id(image), "size": len(image),
            "sha256": hashlib.sha256(image).hexdigest()}
    if info["project"] != PROJECT_NAME:
        return {**info, "ok": False, "error": f"The image is the firmware of {info['project'] or 'another project'}, "
                                              "not the Host Key display"}
    return info


def _fields(line: str) -> dict[str, str]:
    return dict(part.split("=", 1) for part in line.split("|")[1:] if "=" in part)


def _wait_frame(link: Link, frame: str, timeout: float, skip: Callable[[dict[str, str]], bool] = lambda f: False
                ) -> Optional[dict[str, str]]:
    """The next HB1 line of type frame within timeout, as fields (field order carries no meaning); other lines, and
    frames skip() passes over, are skipped."""
    deadline = time.monotonic() + timeout
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            return None
        line = link.read_line(left)
        if line is None or not line.startswith("HB1|"):
            continue
        fields = _fields(line)
        if fields.get("T") == frame and not skip(fields):
            return fields


def send_update(link: Link, image: bytes, frame: Callable[..., str],
                progress: Optional[Callable[[int, int], None]] = None, window: int = WINDOW) -> UpdateResult:
    """Sends image into the display's spare slot. frame(type, **fields) builds an HB1 line (the caller adds SEQ).
    Returns once the display answered DONE with this image's SHA-256 (it restarts half a second later); raises
    UpdateError otherwise, after telling the display to ABORT.

    The display answers every DATA frame, in the order they arrive, with the next offset it wants and (FOR) the offset
    of the frame answered. Frames in flight are a list kept in that order: at most `window` (and the display's WIN)
    are sent and unanswered, so its receive buffer never overflows. An answer to the frame at the wanted offset that
    does not move it means that frame was refused: sending goes back there. Frames already behind it are refused in
    their turn and their answers just take them off the list. With no answer for ACK_WAIT_S everything in flight is
    taken as lost."""
    started = time.monotonic()
    sha = hashlib.sha256(image).hexdigest()
    link.write_line(frame("UPD", OP="BEGIN", SIZE=str(len(image)), SHA=sha))
    # An ACK left over from an earlier, abandoned run is not BEGIN's answer.
    ready = _wait_frame(link, "UPD", 10.0, skip=lambda f: f.get("OP") == "ACK")
    if ready is None:
        raise UpdateError("TIMEOUT", "the display did not answer BEGIN")
    if ready.get("OP") != "READY":
        raise UpdateError(ready.get("CODE", "?"), f"BEGIN refused: {ready.get('CODE', ready)}")
    try:
        chunk = int(ready["CHUNK"])
        window = max(1, min(window, int(ready.get("WIN") or 1)))
    except (KeyError, ValueError):
        raise UpdateError("ARGS", f"READY not understood: {ready}") from None
    slot = ready.get("SLOT", "")
    try:
        result = _send_chunks(link, image, frame, chunk, window, progress)
        link.write_line(frame("UPD", OP="END"))
        # Answers to frames still on their way may come before END's.
        done = _wait_frame(link, "UPD", END_WAIT_S, skip=lambda f: f.get("OP") == "ACK")
        if done is None:
            raise UpdateError("TIMEOUT", "the display did not answer END")
        if done.get("OP") != "DONE":
            raise UpdateError(done.get("CODE", "?"), f"END refused: {done.get('CODE', done)}")
        if not hmac.compare_digest(done.get("SHA", "").lower(), sha):
            raise UpdateError("SHA", "the display's DONE names another image")
    except Exception:
        try:
            link.write_line(frame("UPD", OP="ABORT"))
        except Exception:  # noqa: BLE001  the link may be the reason we are here
            pass
        raise
    return UpdateResult(slot=done.get("SLOT", slot), seconds=time.monotonic() - started, resends=result,
                        window=window)


def _send_chunks(link: Link, image: bytes, frame: Callable[..., str], chunk: int, window: int,
                 progress: Optional[Callable[[int, int], None]]) -> int:
    """The DATA part of send_update. Returns how many times it went back."""
    size = len(image)
    acked = 0                  # the display has every byte below this
    sent = 0                   # the next frame goes from here
    in_flight: list[int] = []  # offsets of frames sent and not yet answered, oldest first
    last_progress = time.monotonic()
    rewinds_here = 0
    resends = 0
    while acked < size:
        while sent < size and len(in_flight) < window:
            piece = image[sent:sent + chunk]
            link.write_line(frame("UPD", OP="DATA", OFF=str(sent), D=base64.b64encode(piece).decode("ascii"),
                                  CRC=f"{zlib.crc32(piece) & 0xFFFFFFFF:08x}"))
            in_flight.append(sent)
            sent += len(piece)
        if time.monotonic() - last_progress > NO_PROGRESS_S:
            raise UpdateError("TIMEOUT", f"no progress for {NO_PROGRESS_S:.0f} s at {acked} of {size} bytes")
        answer = _wait_frame(link, "UPD", ACK_WAIT_S)
        if answer is None:
            in_flight.clear()      # nothing heard: what was in flight is gone
            sent = acked
            resends += 1
            continue
        if answer.get("OP") != "ACK":
            raise UpdateError(answer.get("CODE", "?"), f"refused at {acked}: {answer.get('CODE', answer)}")
        try:
            wanted = int(answer.get("OFF", ""))
            answered = int(answer["FOR"]) if "FOR" in answer else (in_flight[0] if in_flight else -1)
        except ValueError:
            raise UpdateError("ARGS", f"an answer not understood: {answer}") from None
        if wanted > size or wanted < acked:
            raise UpdateError("ARGS", f"the display asked for {wanted} (it had {acked} of {size})")
        if answered in in_flight:
            in_flight.remove(answered)
        if wanted > acked:
            acked = wanted
            sent = max(sent, acked)
            last_progress = time.monotonic()
            rewinds_here = 0
            if progress is not None:
                progress(acked, size)
        elif answered == acked:
            # The frame at the wanted offset was refused (damaged on the way): send from there again. The frames
            # behind it stay on the list until their own (refusing) answers arrive, so the window stays true.
            rewinds_here += 1
            if rewinds_here > MAX_REWINDS:
                raise UpdateError("REFUSED", f"the frame at {acked} was refused {MAX_REWINDS} times")
            sent = acked
            resends += 1
    return resends


# ---- Crash records ---------------------------------------------------------------------------------------------------

def read_crash_record(link: Link, frame: Callable[..., str], timeout: float = 20.0) -> Optional[tuple[bytes, str]]:
    """Asks for the crash record and returns (its bytes, its SHA-256), checked, or None when the display has none.
    Raises UpdateError when it is refused, damaged on the display (DAMAGED) or on the way."""
    link.write_line(frame("CORE", OP="GET"))
    first = _wait_frame(link, "CORE", timeout)
    if first is None:
        raise UpdateError("TIMEOUT", "the display did not answer CORE GET")
    if first.get("OP") == "NONE":
        return None
    if first.get("OP") != "BEGIN":
        raise UpdateError(first.get("CODE", "?"), f"crash record refused: {first.get('CODE', first)}")
    size = int(first["SIZE"])
    want = first.get("SHA", "").lower()
    data = bytearray()
    while True:
        part = _wait_frame(link, "CORE", timeout)
        if part is None:
            raise UpdateError("TIMEOUT", f"the crash record stopped at {len(data)} of {size} bytes")
        op = part.get("OP")
        if op == "DATA":
            if int(part.get("OFF", "-1")) != len(data):
                raise UpdateError("ORDER", f"crash record piece at {part.get('OFF')} while {len(data)} were read")
            try:
                data += base64.b64decode(part.get("D", ""), validate=True)
            except (ValueError, TypeError):
                raise UpdateError("DATA", f"a crash record piece at {len(data)} arrived damaged") from None
        elif op == "END":
            break
        else:
            raise UpdateError(part.get("CODE", "?"), f"crash record failed: {part}")
    if len(data) != size:
        raise UpdateError("SIZE", f"the crash record has {len(data)} bytes, not {size}")
    if hashlib.sha256(data).hexdigest() != want:
        raise UpdateError("SHA", "the crash record arrived damaged")
    return bytes(data), want


def erase_crash_record(link: Link, frame: Callable[..., str], sha: str, timeout: float = 15.0) -> bool:
    """Erases the record of this SHA-256 (the one read); one written since stays (False)."""
    link.write_line(frame("CORE", OP="ERASE", SHA=sha))
    answer = _wait_frame(link, "CORE", timeout)
    return answer is not None and answer.get("OP") == "ERASED"


# ---- Recovery --------------------------------------------------------------------------------------------------------

def check_archive(build_dir: Path, with_bootloader: bool = False) -> None:
    """Every file recovery writes is there and matches the archive's SHA256SUMS. Raises ValueError otherwise."""
    sums: dict[str, str] = {}
    sums_file = build_dir / "SHA256SUMS"
    if not sums_file.is_file():
        raise ValueError(f"{sums_file} is missing: not an archived build")
    for row in sums_file.read_text().splitlines():
        digest, _, name = row.partition("  ")
        if name:
            sums[name.strip()] = digest.strip()
    names = [name for _, name in RECOVERY_LAYOUT] + ([BOOTLOADER[1]] if with_bootloader else [])
    for name in names:
        path = build_dir / name
        if not path.is_file():
            raise ValueError(f"{path} is missing: recovery needs a whole archived build")
        if sums.get(name) != hashlib.sha256(path.read_bytes()).hexdigest():
            raise ValueError(f"{path} does not match the archive's SHA256SUMS")


def same_partition_table(archive_table: bytes, device_table: bytes) -> bool:
    """The archived build's partition table is the one on the display (as read back from 0x8000): otherwise its
    otadata and app addresses would land in other partitions."""
    n = min(len(archive_table), PARTITION_TABLE_LEN)
    return archive_table[:n] == device_table[:n]


def read_table_command(esptool: list[str], port: str, out: Path) -> list[str]:
    """Reads the display's partition table, so recovery can check it first."""
    return [*esptool, "--chip", "esp32s3", "--port", port, "--before", "default_reset", "--after", "no_reset",
            "read_flash", hex(PARTITION_TABLE_ADDR), hex(PARTITION_TABLE_LEN), str(out)]


def recovery_command(esptool: list[str], port: str, build_dir: Path, with_bootloader: bool = False) -> list[str]:
    """The esptool command that puts an archived build back on a display whose firmware does not run.

    The chip's USB-Serial-JTAG lets esptool reset it into its ROM loader over the cable, whatever the firmware is
    doing, so no button is pressed. The partition table, otadata (boot ota_0) and the app in ota_0 are written (and the
    bootloader if asked); settings and the page layout (NVS) are kept (erase_settings_command clears them, for a crash
    that comes from saved settings). A watchdog reset then leaves the loader. Run check_archive and
    same_partition_table first."""
    files: list[str] = []
    layout = ((BOOTLOADER,) if with_bootloader else ()) + RECOVERY_LAYOUT
    for addr, name in layout:
        path = build_dir / name
        if not path.is_file():
            raise FileNotFoundError(f"{path} is missing: recovery needs a whole archived build")
        files += [hex(addr), str(path)]
    return [*esptool, "--chip", "esp32s3", "--port", port, "--before", "default_reset", "--after", "watchdog_reset",
            "write_flash", *files]


def reset_command(esptool: list[str], port: str) -> list[str]:
    """Leaves the ROM loader that read_table_command stays in, when nothing is written: the display restarts its
    firmware."""
    return [*esptool, "--chip", "esp32s3", "--port", port, "--before", "no_reset", "--after", "watchdog_reset",
            "read_mac"]


def erase_settings_command(esptool: list[str], port: str) -> list[str]:
    """Erases NVS (settings, Wi-Fi for Wake Host, the page layout): the display starts on its defaults."""
    return [*esptool, "--chip", "esp32s3", "--port", port, "--before", "default_reset", "--after", "no_reset",
            "erase_region", hex(NVS_REGION[0]), hex(NVS_REGION[1])]


def first_install_commands(esptool: list[str], port: str, build_dir: Path) -> list[list[str]]:
    """The esptool commands that move a display from ESPHome (held in download mode) to this firmware: NVS and the
    core dump region are erased (ESPHome's layout leaves other data there), then the whole build is written with its
    bootloader. Run check_archive(with_bootloader=True) first, and refuse a display that already has this table."""
    def erase(start: int, size: int) -> list[str]:
        return [*esptool, "--chip", "esp32s3", "--port", port, "--before", "default_reset", "--after", "no_reset",
                "erase_region", hex(start), hex(size)]
    return [erase(*NVS_REGION), erase(*COREDUMP_REGION),
            recovery_command(esptool, port, build_dir, with_bootloader=True)]
