from __future__ import annotations

from io import BytesIO
from typing import Tuple

from PIL import Image, ImageOps


def normalize_for_device(
    body: bytes,
    *,
    max_size: Tuple[int, int] = (180, 180),
    quality: int = 85,
) -> tuple[bytes, str]:
    """Convert upstream artwork into a device-safe baseline JPEG."""
    with Image.open(BytesIO(body)) as img:
        normalized = ImageOps.exif_transpose(img).convert("RGB")
        normalized.thumbnail(max_size, Image.Resampling.LANCZOS)
        out = BytesIO()
        normalized.save(out, format="JPEG", quality=quality, progressive=False, optimize=True)
    return out.getvalue(), "image/jpeg"
