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


def test_clicking_away_hides_the_bar_whatever_the_microphone_is_doing():
    """Clicking anywhere off the bar puts it away; a running task and the Allow gate stay put."""
    block = blur_block()
    assert "barListening" not in block, "the microphone must no longer decide whether a click away hides the bar"
    assert "if (barMode === 'working' || barMode === 'confirm') return;" in block
    assert "(barMode === 'idle' || barMode === 'done') && bar && !bar.isFocused()" in block


def test_the_bar_can_be_dragged_by_its_card():
    assert "bar:drag-start" in MAIN and "bar:drag-end" in MAIN
    assert "function dragBar(" in MAIN and "function stopBarDrag(" in MAIN
    assert "BAR_PLACE()" in MAIN, "the spot it was dragged to is remembered"
    bar_ts = (Path(__file__).resolve().parents[1] / "desktop" / "src" / "ui" / "bar.ts").read_text(encoding="utf-8")
    assert "api.ui('bar:drag-start'" in bar_ts and "closest('button, input, textarea, a')" in bar_ts
