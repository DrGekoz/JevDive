"""Fit a screenshot into the dimensions TypeSafe's System One accepts.

Live probes on api.typesafe.ai/v1/systemone with ``TypeSafe-Danger-Zone-Images: true``
pinned the window exactly: every edge must be between 280 and 1568 pixels. A real
1920x1080 desktop capture was refused with ``400 Invalid image dimensions``, and so was
JevDive's own 1280x180 bar capture; 1280x720, 1536x864 and 1568x882 passed. 279x279
failed and 280x280 passed; 1568x882 passed and 1569x882 failed.
"""

from __future__ import annotations

import io

MIN_EDGE = 280
MAX_EDGE = 1568


def fit(image: bytes, *, min_edge: int = MIN_EDGE, max_edge: int = MAX_EDGE) -> bytes:
    """The same picture as a JPEG with both edges inside [min_edge, max_edge].

    Too-large captures are scaled down; a short, wide capture whose short side would
    stay under the floor is padded (never stretched), so the image the model sees
    keeps its proportions.
    """
    from PIL import Image

    with Image.open(io.BytesIO(image)) as opened:
        picture = opened.convert("RGB")
    width, height = picture.size
    if width <= 0 or height <= 0:
        return image
    scale = min(1.0, max_edge / max(width, height))
    if min(width, height) * scale < min_edge:
        scale = min(max_edge / max(width, height), min_edge / min(width, height))
    if scale != 1.0:
        picture = picture.resize(
            (max(1, round(width * scale)), max(1, round(height * scale))), Image.Resampling.LANCZOS
        )
    if min(picture.size) < min_edge:
        canvas = Image.new("RGB", (max(picture.width, min_edge), max(picture.height, min_edge)), (0, 0, 0))
        canvas.paste(picture, ((canvas.width - picture.width) // 2, (canvas.height - picture.height) // 2))
        picture = canvas
    out = io.BytesIO()
    picture.save(out, "JPEG", quality=85)
    return out.getvalue()
