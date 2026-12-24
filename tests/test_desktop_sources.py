"""Guards on the desktop app's main process, read straight from its source.

The main process has no headless seam, so these lock the few behaviours that were
proven live against the running window and would otherwise regress silently.
"""

from pathlib import Path

MAIN = (Path(__file__).resolve().parents[1] / "desktop" / "src" / "main.ts").read_text(encoding="utf-8")


def blur_block() -> str:
    start = MAIN.index("bar.on('blur'")
    return MAIN[start:MAIN.index("bar.on('focus'", start)]


def test_the_blurred_bar_waits_a_moment_before_hiding():
    """A screenshot tool takes focus before it captures, so blur must not hide the bar at once."""
    block = blur_block()
    assert "setTimeout" in block and "BLUR_GRACE_MS" in block
    assert "bar?.hide();" not in block, "the blur handler must not hide the bar synchronously"
    assert "bar.on('focus', () => clearTimeout(blurTimer))" in MAIN, "refocusing must cancel the pending hide"


def test_the_bar_only_steps_aside_for_a_voice_driven_bar():
    block = blur_block()
    assert "barListening && (barMode === 'idle' || barMode === 'done')" in block
