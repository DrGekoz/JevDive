"""Guards on the desktop app's main process, read straight from its source.

The main process has no headless seam, so these lock the few behaviours that were
proven live against the running window and would otherwise regress silently.
"""

import re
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
    assert "bar:drag-start" in MAIN and "bar:drag-move" in MAIN and "bar:drag-end" in MAIN
    assert "function barDragStart(" in MAIN and "function barDragMove(" in MAIN and "function stopBarDrag(" in MAIN
    assert "BAR_PLACE()" in MAIN, "the spot it was dragged to is remembered"
    assert "setInterval(() => {\n    if (!bar" not in MAIN, "a timer polling the cursor fought the pointer: moves arrive as events"
    assert "if (barDragging) return;" in MAIN, "nothing may re-place the window while the pointer is dragging it"
    bar_ts = (Path(__file__).resolve().parents[1] / "desktop" / "src" / "ui" / "bar.ts").read_text(encoding="utf-8")
    assert "api.ui('bar:drag-start'" in bar_ts and "api.ui('bar:drag-move'" in bar_ts
    assert "closest('button, input, textarea, a')" in bar_ts


def test_settings_save_fits_the_ipc_payload_cap():
    """settings.save carries 21 fields since the Modelless Actions toggle; the cap must clear it."""
    assert "entries.length > MAX_FIELDS" in MAIN
    cap = re.search(r"const MAX_FIELDS = (\d+);", MAIN)
    assert cap is not None and int(cap.group(1)) >= 30
    settings_ts = (Path(__file__).resolve().parents[1] / "desktop" / "src" / "ui" / "settings.ts").read_text(encoding="utf-8")
    sent = settings_ts[settings_ts.index("api.request('settings.save', {") :]
    sent = sent[: sent.index("}))")]
    fields = re.findall(r"^\s{6}(\w+):", sent, re.M)
    assert len(fields) >= 20, fields
    assert int(cap.group(1)) >= len(fields)
