#!/usr/bin/env python3
"""Scan what ships for secrets and home-specific details before a release or publishing.

Scans the tracked files (except the dev handoffs listed in PRIVATE) and any built artifacts given as arguments
(.zip, .txz, .bin are opened). Prints file:line and the kind of finding, never the matched value.

Extra terms (house names, the home network's name) come from ~/.config/host-bridge/export-deny.txt, one per line,
and from the values in esphome/secrets.yaml when it exists. Exit 1 when anything is found.
"""

from __future__ import annotations

import ipaddress
import re
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PRIVATE = ("docs/HANDOFF_", "docs/FIRMWARE_BUILDER_HANDOFF.md", "docs/STEP7_BRIEF.md", "docs/analysis-",
           "docs/page-editor-", "docs/BASELINE.md", "docs/ESPHOME_PACKAGING_PLAN.md",
           "docs/HOST_BRIDGE_FIRMWARE_BUILDER_PLAN.md")
DENY_FILE = Path.home() / ".config" / "host-bridge" / "export-deny.txt"

PATTERNS = {
    "private key": re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "GitHub token": re.compile(rb"\b(?:ghp|gho|ghs|ghu|github_pat)_[A-Za-z0-9_]{20,}"),
    "API key": re.compile(rb"\b(?:sk-[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16})\b"),
    "e-mail address": re.compile(rb"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
    "private IP address": re.compile(rb"\b(?:10|172|192)\.\d{1,3}\.\d{1,3}\.\d{1,3}\b"),
    "home directory": re.compile(rb"/(?:Users|home)/(?!\$|<|runner\b|user\b|USER\b|pi\b)[a-z][a-z0-9_-]+/"),
}
ALLOWED_IPS = {"172.30.32.2", "192.168.1.20", "192.168.6.2"}  # HA ingress; sample addresses in demos and tests
ALLOWED_EMAILS = (b"noreply@anthropic.com", b"users.noreply.github.com", b"@example.", b"git@github.com")


def deny_terms() -> list[bytes]:
    terms: list[str] = []
    if DENY_FILE.is_file():
        terms += [t.strip() for t in DENY_FILE.read_text().splitlines() if t.strip() and not t.startswith("#")]
    secrets = REPO / "esphome" / "secrets.yaml"
    if secrets.is_file():
        for line in secrets.read_text().splitlines():
            key, _, value = line.partition(":")
            value = value.strip().strip("'\"")
            if key.strip() and not key.startswith("#") and len(value) >= 4:
                terms.append(value)
    return [t.encode() for t in dict.fromkeys(terms)]


def private_ip(raw: bytes) -> bool:
    try:
        ip = ipaddress.ip_address(raw.decode())
    except ValueError:
        return False
    return ip.is_private and not ip.is_loopback and str(ip) not in ALLOWED_IPS and not str(ip).startswith("192.0.2.")


def scan(name: str, data: bytes, terms: list[bytes], found: list[str]) -> None:
    for number, line in enumerate(data.split(b"\n"), 1):
        for kind, pattern in PATTERNS.items():
            for match in pattern.finditer(line):
                hit = match.group(0)
                if kind == "e-mail address" and any(a in hit for a in ALLOWED_EMAILS):
                    continue
                if kind == "private IP address" and not private_ip(hit):
                    continue
                found.append(f"{name}:{number}: {kind}")
        lower = line.lower()
        for index, term in enumerate(terms, 1):
            if term.lower() in lower:
                found.append(f"{name}:{number}: deny-list term #{index}")


def artifact_members(path: Path):
    if path.suffix == ".zip":
        with zipfile.ZipFile(path) as z:
            for info in z.infolist():
                if not info.is_dir():
                    yield f"{path.name}!{info.filename}", z.read(info)
    elif path.suffix in (".txz", ".tgz") or path.name.endswith(".tar.xz"):
        with tarfile.open(path) as t:
            for member in t.getmembers():
                if member.isfile() and "/vendor/" not in member.name:
                    yield f"{path.name}!{member.name}", t.extractfile(member).read()
    else:
        yield path.name, path.read_bytes()


def main() -> int:
    terms = deny_terms()
    found: list[str] = []
    tracked = subprocess.run(["git", "ls-files", "-z"], cwd=REPO, capture_output=True, check=True).stdout
    for rel in tracked.decode().split("\0"):
        if not rel or rel.startswith(PRIVATE) or rel == "scripts/export_check.py":
            continue
        path = REPO / rel
        if path.is_file():
            scan(rel, path.read_bytes(), terms, found)
    for arg in sys.argv[1:]:
        for name, data in artifact_members(Path(arg)):
            scan(name, data, terms, found)
    for line in found:
        print(line)
    print(f"export check: {len(found)} finding(s), {len(terms)} deny-list term(s)"
          + ("" if DENY_FILE.is_file() else f"; no {DENY_FILE}"))
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
