"""Screenshots are fitted to the dimensions TypeSafe accepts (280..1568 per edge)."""

import io

from PIL import Image

from jevdive.decision import screen_image


def jpeg(width, height, colour=(90, 120, 200)):
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), colour).save(buffer, "JPEG", quality=85)
    return buffer.getvalue()


def size(data):
    return Image.open(io.BytesIO(data)).size


def test_a_full_desktop_capture_is_scaled_under_the_ceiling_and_keeps_its_shape():
    fitted = screen_image.fit(jpeg(1920, 1080))
    width, height = size(fitted)
    assert max(width, height) == screen_image.MAX_EDGE
    assert abs(width / height - 1920 / 1080) < 0.01


def test_a_short_wide_capture_is_padded_up_to_the_floor_not_stretched():
    width, height = size(screen_image.fit(jpeg(1280, 180)))
    assert (width, height) == (screen_image.MAX_EDGE, screen_image.MIN_EDGE)


def test_a_tiny_image_is_lifted_to_the_floor():
    width, height = size(screen_image.fit(jpeg(64, 40)))
    assert min(width, height) == screen_image.MIN_EDGE


def test_a_tall_narrow_capture_keeps_the_long_edge_inside_the_ceiling():
    width, height = size(screen_image.fit(jpeg(200, 1500)))
    assert max(width, height) <= screen_image.MAX_EDGE and min(width, height) >= screen_image.MIN_EDGE


def test_an_image_already_inside_the_window_is_only_re_encoded():
    assert size(screen_image.fit(jpeg(1280, 720))) == (1280, 720)
