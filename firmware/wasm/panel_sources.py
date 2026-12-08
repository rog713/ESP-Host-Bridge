"""The files the display panel's WebAssembly module is built from, and one digest over them.

build.py writes the digest into the module's manifest.json; Host Bridge's test (host-bridge/core/tests/
test_display_panel.py) recomputes it from the tree and fails when the display's UI changed without a rebuild.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

EMSDK_VERSION = "7.0.1"
HERE = Path(__file__).resolve().parent          # firmware/wasm
FIRMWARE = HERE.parent                          # firmware
APP = FIRMWARE / "app"
MAIN = APP / "main"


def source_files() -> list[Path]:
    """The display's ui/ (with its fonts) and state/, the HB1 parser and the wake packet builder it links with, the
    LVGL configuration of the Mac renders (which the module shares), and the panel's own shim and build files."""
    files = sorted((MAIN / "ui").rglob("*.c")) + sorted((MAIN / "ui").rglob("*.h"))
    files += sorted((MAIN / "state").glob("*.[ch]"))
    files += [MAIN / "link" / "hb1.c", MAIN / "link" / "hb1.h", MAIN / "net" / "wol_packet.c",
              MAIN / "net" / "wol_packet.h", APP / "tests" / "render" / "lv_conf.h"]
    files += [HERE / name for name in ("hk_panel.c", "build.py", "check.mjs", "panel_sources.py")]
    return files


def lvgl_version() -> str:
    """The LVGL the firmware pins (main/idf_component.yml)."""
    text = (MAIN / "idf_component.yml").read_text()
    match = re.search(r"lvgl/lvgl:\s*\n\s*version:\s*\"?([^\"\n]+)\"?", text) or re.search(
        r"lvgl/lvgl:\s*\"?([^\"\n]+)\"?", text)
    return match.group(1).strip() if match else ""


def sources_sha256() -> str:
    """One digest of every source file (its path under firmware/ and its bytes), the LVGL version and the emsdk
    version."""
    digest = hashlib.sha256(f"emsdk {EMSDK_VERSION}\0lvgl {lvgl_version()}\0".encode())
    for path in sorted(set(source_files()), key=lambda p: str(p.relative_to(FIRMWARE))):
        digest.update(str(path.relative_to(FIRMWARE)).encode() + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()
