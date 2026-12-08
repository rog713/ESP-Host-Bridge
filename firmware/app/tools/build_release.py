#!/usr/bin/env python3
"""Build a Host Key firmware release: idf.py build, archive with the ELF, release zip.

Run from an ESP-IDF shell (idf.py on PATH):
  python3 firmware/app/tools/build_release.py [--out DIR] [--allow-dirty] [--no-build]

Writes firmware/app/elf-archive/<version>-<build>/ (SHA256SUMS, bootloader.bin, partition-table.bin,
ota_data_initial.bin, host_key.bin, host_key.elf) and <out>/host-key-<version>-<build>.zip (the same without the ELF).
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
REPO = APP.parents[1]
BUILD = APP / "build"
FILES = {
    "bootloader.bin": BUILD / "bootloader" / "bootloader.bin",
    "partition-table.bin": BUILD / "partition_table" / "partition-table.bin",
    "ota_data_initial.bin": BUILD / "ota_data_initial.bin",
    "host_key.bin": BUILD / "host_key.bin",
    "host_key.elf": BUILD / "host_key.elf",
}
APP_DESC_MAGIC = 0xABCD5432


def fail(message: str) -> None:
    print(f"build_release: {message}", file=sys.stderr)
    sys.exit(1)


def image_facts(image: bytes) -> tuple[str, str, str]:
    if len(image) < 0x100 or image[0] != 0xE9 or int.from_bytes(image[0x20:0x24], "little") != APP_DESC_MAGIC:
        fail("build/host_key.bin is not an ESP app image")
    text = lambda start, n: image[start:start + n].split(b"\0", 1)[0].decode("ascii", "replace")  # noqa: E731
    return text(0x30, 32), text(0x50, 32), image[0xB0:0xB8].hex()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, default=APP / "release")
    ap.add_argument("--allow-dirty", action="store_true")
    ap.add_argument("--no-build", action="store_true", help="package the existing build/")
    args = ap.parse_args()

    version = (APP / "version.txt").read_text().strip()
    dirty = subprocess.run(["git", "status", "--porcelain", "--", "firmware", "contracts"], cwd=REPO,
                           capture_output=True, text=True).stdout.strip()
    if dirty and not args.allow_dirty:
        fail("firmware/ or contracts/ has uncommitted changes (--allow-dirty to build anyway)")
    sdkconfig = APP / "sdkconfig"
    if sdkconfig.is_file() and "CONFIG_HK_BENCH_BAD_IMAGE=y" in sdkconfig.read_text():
        fail("sdkconfig has the bench bad image on")

    if not args.no_build:
        if shutil.which("idf.py") is None:
            fail("idf.py not found: run from an ESP-IDF shell (source export.sh)")
        subprocess.run(["idf.py", "build"], cwd=APP, check=True)

    for name, path in FILES.items():
        if not path.is_file():
            fail(f"missing {path.relative_to(APP)}")
    image_version, project, build = image_facts(FILES["host_key.bin"].read_bytes())
    if project != "host_key":
        fail(f"project is {project!r}, not host_key")
    if image_version != version:
        fail(f"image says {image_version}, version.txt says {version}")

    tag = f"{version}-{build}"
    archive = APP / "elf-archive" / tag
    archive.mkdir(parents=True, exist_ok=True)
    sums = []
    for name, path in sorted(FILES.items()):
        shutil.copy2(path, archive / name)
        sums.append(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {name}\n")
    (archive / "SHA256SUMS").write_text("".join(sums))

    args.out.mkdir(parents=True, exist_ok=True)
    zip_path = args.out / f"host-key-{tag}.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(archive / "SHA256SUMS", "SHA256SUMS")
        for name in sorted(FILES):
            if name != "host_key.elf":
                z.write(archive / name, name)

    sys.path.insert(0, str(REPO / "host-bridge" / "core" / "esp_host_bridge"))
    try:
        import firmware_usb
    except ImportError:
        firmware_usb = None
    if firmware_usb is not None:
        firmware_usb.check_archive(archive, with_bootloader=True)

    print(f"firmware {version}, build {build}")
    print(f"archive  {archive}")
    print(f"release  {zip_path}")


if __name__ == "__main__":
    main()
