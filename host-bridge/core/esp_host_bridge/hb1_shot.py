"""HB1 screenshots (contracts/hb1/README.md, "Screenshots"): the host's request, the display's coding of a picture,
and the host's assembler that turns the display's SHOT lines back into one checked picture.

The display codes; Host Bridge only decodes. The encoder here writes the contract vectors and plays the display in
tests, and must give exactly what the display's C encoder gives (state/hk_shot.c), which the vectors check on both.
"""

from __future__ import annotations

import base64
import struct
import time
import zlib
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Mapping, Optional, Sequence

FMT = "RGB565LE"
ENC = "RLE16"
CHUNK_MAX = 2700          # bytes of coded rows per DATA line, before base64
GIVE_UP_S = 5.0           # no SHOT line for the picture being received for this long: dropped
LAYER_NAMES = ("BOOT", "SAVER", "DARK", "OFFLINE", "CARD", "TOAST", "UPDATE")


def request_fields() -> Dict[str, str]:
    """The host's T=SHOT fields (SEQ is added by the frame builder)."""
    return {"OP": "GET"}


# ---- RLE16 ---------------------------------------------------------------------------------------------------------

def encode_row(pixels: Sequence[int]) -> bytes:
    """One row in RLE16, coded greedily as the display does."""
    out = bytearray()
    literal: List[int] = []

    def flush_literal() -> None:
        while literal:
            part = literal[:128]
            del literal[:128]
            out.append(len(part) - 1)
            for px in part:
                out.extend(struct.pack("<H", px))

    i, n = 0, len(pixels)
    while i < n:
        run = 1
        while i + run < n and run < 129 and pixels[i + run] == pixels[i]:
            run += 1
        if run >= 2:
            flush_literal()
            out.append(run + 126)
            out += struct.pack("<H", pixels[i])
            i += run
        else:
            literal.append(pixels[i])
            if len(literal) == 128:
                flush_literal()
            i += 1
    flush_literal()
    return bytes(out)


def decode_row(data: bytes, pos: int, width: int) -> tuple[List[int], int]:
    """Decodes one row of width pixels starting at data[pos]; returns the pixels and where the next row starts.
    Raises ValueError when the data ends early or a packet runs past the row's end."""
    row: List[int] = []
    while len(row) < width:
        if pos >= len(data):
            raise ValueError("data ends inside a row")
        h = data[pos]
        pos += 1
        if h < 128:
            count = h + 1
            if pos + 2 * count > len(data) or len(row) + count > width:
                raise ValueError("literal packet runs past the row or the data")
            row.extend(struct.unpack_from(f"<{count}H", data, pos))
            pos += 2 * count
        else:
            count = h - 126
            if pos + 2 > len(data) or len(row) + count > width:
                raise ValueError("repeat packet runs past the row or the data")
            row.extend([struct.unpack_from("<H", data, pos)[0]] * count)
            pos += 2
    return row, pos


def crc_of(pixels: Iterable[int]) -> str:
    return f"{zlib.crc32(pack_pixels(pixels)) & 0xFFFFFFFF:08x}"


def pack_pixels(pixels: Iterable[int]) -> bytes:
    px = list(pixels)
    return struct.pack(f"<{len(px)}H", *px)


def encode_lines(pixels: Sequence[int], width: int, height: int, *, shot_id: int, page: str, layers: Sequence[str] = (),
                 chunk_max: int = CHUNK_MAX, ms: int = 0) -> List[str]:
    """The display's whole answer to OP=GET, as lines without newlines: BEGIN, the DATA lines, END."""
    lines = [f"HB1|T=SHOT|OP=BEGIN|ID={shot_id}|W={width}|H={height}|FMT={FMT}|ENC={ENC}|PAGE={page}|"
             f"LAYERS={','.join(layers)}"]
    y = 0
    while y < height:
        chunk = bytearray()
        first = y
        while y < height:
            row = encode_row(pixels[y * width:(y + 1) * width])
            if chunk and len(chunk) + len(row) > chunk_max:
                break
            chunk += row
            y += 1
        lines.append(f"HB1|T=SHOT|OP=DATA|ID={shot_id}|Y={first}|N={y - first}|D={base64.b64encode(bytes(chunk)).decode()}")
    lines.append(f"HB1|T=SHOT|OP=END|ID={shot_id}|CRC={crc_of(pixels)}|MS={ms}")
    return lines


# ---- The host's assembler -------------------------------------------------------------------------------------------

@dataclass
class Shot:
    """One complete, checked picture."""
    shot_id: int
    width: int
    height: int
    page: str
    layers: List[str]
    pixels: bytes            # RGB565, 2 bytes a pixel little-endian, row after row
    crc: str
    draw_ms: int
    received_at: float       # Unix time when END arrived
    began_at: float          # Unix time when BEGIN arrived (about when the display drew it)

    def as_dict(self) -> Dict[str, object]:
        return {"id": self.shot_id, "w": self.width, "h": self.height, "page": self.page, "layers": list(self.layers),
                "crc": self.crc, "draw_ms": self.draw_ms, "at": self.received_at, "began_at": self.began_at,
                "fmt": FMT, "rgb565": base64.b64encode(self.pixels).decode("ascii")}


@dataclass
class _Partial:
    shot_id: int
    width: int
    height: int
    page: str
    layers: List[str]
    began_at: float
    last_at: float
    next_row: int = 0
    rows: bytearray = field(default_factory=bytearray)


class ShotAssembler:
    """Collects one picture at a time from the display's SHOT lines (their parsed fields). feed() returns a Shot when
    one completes and checks out; problems go to self.error (the last one) and drop the picture."""

    MAX_W, MAX_H = 1024, 1024

    def __init__(self, clock=time.time) -> None:
        self.clock = clock
        self._partial: Optional[_Partial] = None
        self.error = ""

    def busy(self) -> bool:
        self._expire()
        return self._partial is not None

    def _drop(self, why: str) -> None:
        self.error = why
        self._partial = None

    def _expire(self) -> None:
        if self._partial is not None and self.clock() - self._partial.last_at > GIVE_UP_S:
            self._drop(f"picture {self._partial.shot_id}: nothing for {GIVE_UP_S:.0f} s")

    def feed(self, fields: Mapping[str, str]) -> Optional[Shot]:
        self._expire()
        op = fields.get("OP", "")
        try:
            shot_id = int(fields.get("ID", ""))
        except ValueError:
            return None
        now = self.clock()
        if op == "BEGIN":
            try:
                width, height = int(fields.get("W", "")), int(fields.get("H", ""))
            except ValueError:
                self._drop("BEGIN without a size")
                return None
            if fields.get("FMT") != FMT or fields.get("ENC") != ENC or not (0 < width <= self.MAX_W and 0 < height <= self.MAX_H):
                self._drop(f"picture {shot_id}: unknown format or size")
                return None
            layers = [x for x in fields.get("LAYERS", "").split(",") if x]
            self._partial = _Partial(shot_id, width, height, fields.get("PAGE", ""), layers, now, now)
            return None
        if op == "ERR":
            self._drop(f"the display sent no picture ({fields.get('CODE', '?')})")
            return None
        p = self._partial
        if p is None or p.shot_id != shot_id:
            return None
        p.last_at = now
        if op == "DATA":
            try:
                y, n = int(fields.get("Y", "")), int(fields.get("N", ""))
                data = base64.b64decode(fields.get("D", ""), validate=True)
            except Exception:
                self._drop(f"picture {shot_id}: a DATA line does not read")
                return None
            if y != p.next_row or n <= 0 or y + n > p.height:
                self._drop(f"picture {shot_id}: rows {y}+{n} out of order (wanted {p.next_row})")
                return None
            pos = 0
            try:
                for _ in range(n):
                    row, pos = decode_row(data, pos, p.width)
                    p.rows += pack_pixels(row)
            except ValueError as e:
                self._drop(f"picture {shot_id}: {e}")
                return None
            if pos != len(data):
                self._drop(f"picture {shot_id}: {len(data) - pos} bytes left over after rows {y}+{n}")
                return None
            p.next_row = y + n
            return None
        if op == "END":
            self._partial = None
            if p.next_row != p.height:
                self.error = f"picture {shot_id}: {p.height - p.next_row} rows missing"
                return None
            crc = f"{zlib.crc32(bytes(p.rows)) & 0xFFFFFFFF:08x}"
            if crc != fields.get("CRC", "").lower():
                self.error = f"picture {shot_id}: CRC {crc} is not the display's {fields.get('CRC', '')}"
                return None
            try:
                draw_ms = int(fields.get("MS", "0") or 0)
            except ValueError:
                draw_ms = 0
            self.error = ""
            return Shot(shot_id, p.width, p.height, p.page, p.layers, bytes(p.rows), crc, draw_ms, now, p.began_at)
        return None


# ---- PNG ---------------------------------------------------------------------------------------------------------

def rgb888_of(px: int) -> tuple[int, int, int]:
    """RGB565 to 8 bits a channel, as the firmware's renders do (tests/render/render_pages.c write_ppm)."""
    return ((px >> 11) & 0x1F) * 255 // 31, ((px >> 5) & 0x3F) * 255 // 63, (px & 0x1F) * 255 // 31


def png_of(pixels: bytes, width: int, height: int) -> bytes:
    px = struct.unpack(f"<{width * height}H", pixels)
    raw = bytearray()
    for y in range(height):
        raw.append(0)
        for value in px[y * width:(y + 1) * width]:
            raw += bytes(rgb888_of(value))

    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) +
            chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + chunk(b"IEND", b""))
