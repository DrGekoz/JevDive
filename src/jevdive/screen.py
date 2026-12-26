"""Screen capture and the mapping between screenshot pixels and real screen pixels.

The model always sees a downscaled screenshot. Every coordinate it returns is in
that image's pixel space, so we keep the scale and monitor offset to map back.
"""

from __future__ import annotations

import base64
import io
import sys
from dataclasses import dataclass

from PIL import Image, ImageChops, ImageDraw

JPEG_QUALITY = 70
VISIBLE = 24  # a pixel brighter or darker than this, 0..255, has changed


@dataclass
class Screenshot:
    image: Image.Image
    scale: float  # real pixels per image pixel
    left: int  # monitor origin in real pixels
    top: int

    @property
    def width(self) -> int:
        return self.image.width

    @property
    def height(self) -> int:
        return self.image.height

    def to_screen(self, x: float, y: float) -> tuple[int, int]:
        x = min(max(x, 0), self.width - 1)
        y = min(max(y, 0), self.height - 1)
        return self.left + round(x * self.scale), self.top + round(y * self.scale)

    def jpeg(self) -> bytes:
        """JPEG at quality 70: a third of the PNG's size and encoded in a tenth of the time, measured."""
        buf = io.BytesIO()
        self.image.convert("RGB").save(buf, "JPEG", quality=JPEG_QUALITY)
        return buf.getvalue()

    def data_url(self) -> str:
        return "data:image/jpeg;base64," + base64.b64encode(self.jpeg()).decode("ascii")


def changed_share(a: Image.Image, b: Image.Image) -> float:
    """The share of pixels, 0..1, that look different in two screenshots."""
    if a.size != b.size:
        return 1.0
    diff = ImageChops.difference(a.convert("L"), b.convert("L"))
    return diff.point(lambda v: 255 if v > VISIBLE else 0).histogram()[255] / (a.width * a.height)


def enable_dpi_awareness() -> None:
    """Make Windows report physical pixels everywhere (capture, mouse, overlay)."""
    if sys.platform != "win32":
        return
    import ctypes

    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def fit(image: Image.Image, max_width: int, left: int = 0, top: int = 0) -> Screenshot:
    scale = 1.0
    if image.width > max_width:
        scale = image.width / max_width
        image = image.resize((max_width, round(image.height / scale)), Image.BILINEAR)
    return Screenshot(image=image, scale=scale, left=left, top=top)


def draw_grid(image: Image.Image, step: int = 100) -> Image.Image:
    """Overlay a faint labelled grid. Vision models place clicks far better with it."""
    img = image.convert("RGB").copy()
    draw = ImageDraw.Draw(img, "RGBA")
    for x in range(step, img.width, step):
        draw.line([(x, 0), (x, img.height)], fill=(255, 0, 80, 60), width=1)
        draw.text((x + 2, 2), str(x), fill=(255, 0, 80, 200))
    for y in range(step, img.height, step):
        draw.line([(0, y), (img.width, y)], fill=(255, 0, 80, 60), width=1)
        draw.text((2, y + 2), str(y), fill=(255, 0, 80, 200))
    return img


def capture(max_width: int = 1280, grid: bool = True) -> Screenshot:
    import mss

    factory = getattr(mss, "MSS", None) or mss.mss  # mss >= 10 renamed the class
    with factory() as sct:
        # monitors[0] is the union of every screen: the whole desktop, not only the primary monitor.
        # A window on a second monitor must be visible, and its coordinates map through left/top.
        mon = sct.monitors[0]
        raw = sct.grab(mon)
    image = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
    shot = fit(image, max_width, mon["left"], mon["top"])
    if grid:
        shot.image = draw_grid(shot.image)
    return shot
