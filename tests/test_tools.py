import json

import pytest
from PIL import Image

from conftest import FakeTime, make_shot

from jevdive.elements import Element, Stale
from jevdive.screen import Screenshot
from jevdive.tools import APP_START, NO_CHANGE, QUIET, SCHEMAS, ToolBox


def box(executor, overlay=None):
    b = ToolBox(executor, capture=lambda: make_shot(scale=2.0), overlay=overlay, sleep=lambda s: None)
    b.look()
    return b


def test_schema_names_unique():
    names = [s["function"]["name"] for s in SCHEMAS]
    assert len(names) == len(set(names))


def test_click_variants(executor, overlay):
    b = box(executor, overlay)
    b.call("click", {"x": 10, "y": 10})
    b.call("double_click", {"x": 10, "y": 10})
    b.call("right_click", {"x": 10, "y": 10})
    assert executor.calls == [
        ("click", 20, 20, "left", 1),
        ("click", 20, 20, "left", 2),
        ("click", 20, 20, "right", 1),
    ]
    assert overlay.calls[0] == ("pulse", 20, 20)


def test_annotate_scales_sizes(executor, overlay):
    b = box(executor, overlay)
    r = b.call("annotate", {"shape": "circle", "x": 10, "y": 5, "w": 20, "h": 10, "text": "here"})
    assert not r.acted
    assert overlay.calls == [("annotate", "circle", {"x": 20, "y": 10, "w": 40, "h": 20}, "here", "#ff3b6b")]


def test_point_and_say_do_not_act(executor, overlay):
    b = box(executor, overlay)
    assert not b.call("point", {"x": 1, "y": 1, "label": "Mute"}).acted
    assert not b.call("say", {"text": "Opening settings"}).acted
    assert executor.calls == []


def test_screenshot_returns_image(executor):
    r = box(executor).call("screenshot", {})
    assert r.screenshot is not None


def test_unknown_tool(executor):
    assert "Unknown tool" in box(executor).call("format_disk", {}).text


def test_wait_is_capped(executor):
    slept = []
    b = ToolBox(executor, capture=make_shot, sleep=slept.append)
    b.call("wait", {"seconds": 999})
    assert slept == [10]


def test_style_captions(executor):
    calls = []

    class Ov:
        def style(self, background, color):
            calls.append((background, color))

    b = ToolBox(executor, capture=make_shot, overlay=Ov(), sleep=lambda s: None)
    assert not b.call("style_captions", {"background": "yellow", "color": "black"}).acted
    assert calls == [("yellow", "black")]


def relative_box(executor, overlay=None):
    b = box(executor, overlay)  # the screenshot is 100x50, the screen twice that
    b.relative = True
    return b


def test_a_model_that_counts_to_1000_clicks_the_right_place(executor):
    b = relative_box(executor)
    b.call("click", {"x": 500, "y": 500})
    b.call("drag", {"x": 0, "y": 0, "x2": 1000, "y2": 1000})
    assert executor.calls == [("click", 100, 50, "left", 1), ("drag", 0, 0, 198, 98)]  # kept on the screen


def test_drawing_is_scaled_for_it_too(executor, overlay):
    relative_box(executor, overlay).call("annotate", {"shape": "box", "x": 100, "y": 100, "w": 500, "h": 500})
    assert overlay.calls == [("annotate", "box", {"x": 20, "y": 10, "w": 100, "h": 50}, "", "#ff3b6b")]


def test_the_list_of_controls_and_a_click_on_one_agree(executor):
    b = ToolBox(executor, capture=make_shot, sleep=lambda s: None, reader=FakeReader([Element("button", "OK", True, (40, 60, 60, 80))]))
    b.relative = True
    assert b.observe(b.look()) == '#1 button "OK" {"x": 250, "y": 700}'  # at 50,70 on a 200x100 screen
    b.call("click", {"x": 250, "y": 700})
    assert executor.calls == [("click", 50, 70, "left", 1)]


def test_the_tools_say_which_scale_to_use(executor):
    b = ToolBox(executor, capture=make_shot, reader=FakeReader([]))  # with the press tool too
    assert "pixels" in json.dumps(b.schemas()) and "1000" not in json.dumps(b.schemas())
    b.relative = True
    assert "pixels" not in json.dumps(b.schemas()) and "1000" in json.dumps(b.schemas())
    b.relative = False
    assert "pixels" in json.dumps(b.schemas())  # the shared descriptions were not changed


def _screens(time, frames):
    """A capture that plays `frames`, a list of (from this time on, colour), against the fake clock."""
    def capture():
        colour = [c for t, c in frames if time.now >= t][-1]
        return Screenshot(Image.new("RGB", (100, 50), colour), 1.0, 0, 0)
    return capture


def test_settle_looks_soon_after_a_small_change(executor):
    time = FakeTime()
    b = ToolBox(executor, capture=_screens(time, [(0, "white")]), sleep=time.sleep, clock=time.clock)
    b.look()
    b.settle(1.5)
    assert NO_CHANGE <= time.now < NO_CHANGE + 0.1


def test_settle_waits_for_a_big_change_to_finish(executor):
    time = FakeTime()
    frames = [(0, "white"), (0.1, "grey"), (0.2, "black"), (0.3, "blue")]  # a menu animating open
    b = ToolBox(executor, capture=_screens(time, frames), sleep=time.sleep, clock=time.clock)
    b.look()
    shot = b.settle(1.5)
    assert shot.image.getpixel((0, 0)) == (0, 0, 255)  # the finished screen, not a frame mid-way
    assert 0.3 + QUIET <= time.now < 0.3 + QUIET + 0.1


def test_settle_gives_up_on_a_screen_that_never_stops(executor):
    time = FakeTime()
    frames = [(i / 10, "white" if i % 2 else "black") for i in range(100)]  # a video
    b = ToolBox(executor, capture=_screens(time, frames), sleep=time.sleep, clock=time.clock)
    b.look()
    b.settle(1.5)
    assert 1.5 <= time.now < 1.6


def test_open_waits_for_the_app_to_appear(executor):
    time = FakeTime()
    frames = [(0, "white"), (1.2, "black")]  # the window shows 1.2 s after launch
    b = ToolBox(executor, capture=_screens(time, frames), sleep=time.sleep, clock=time.clock)
    b.look()
    assert b.call("open", {"target": "notepad"}).slow
    shot = b.settle(4.0, APP_START)
    assert shot.image.getpixel((0, 0)) == (0, 0, 0)


def _launch(executor, kind="app"):
    """An executor whose open() says what it started and records it."""
    opened = []

    def open_target(target):
        opened.append(target)
        return kind

    executor.open = open_target
    return opened


def test_open_brings_the_new_window_to_the_front(executor, monkeypatch):
    from jevdive import tools, windows
    from jevdive.windows import Window

    order = []
    opened = _launch(executor)
    monkeypatch.setattr(windows, "snapshot", lambda: order.append("snapshot") or {})
    monkeypatch.setattr(windows, "foreground", lambda: 1)
    monkeypatch.setattr(windows, "wait_for_app",
                        lambda *a, **k: order.append("wait") or Window(7, "Untitled - Notepad", 222, focused=True))
    b = ToolBox(executor, capture=make_shot, sleep=lambda s: None)
    result = b.call("open", {"target": "notepad"})
    assert result.ok and result.slow and result.acted
    assert order == ["snapshot", "wait"] and opened == ["notepad"]
    assert result.text == 'Opened notepad: "Untitled - Notepad" is in front now. Type into it.'


def test_open_without_a_window_tells_the_model_to_look_first(executor, monkeypatch):
    from jevdive import windows

    _launch(executor)
    monkeypatch.setattr(windows, "snapshot", lambda: {})
    monkeypatch.setattr(windows, "foreground", lambda: 1)
    monkeypatch.setattr(windows, "wait_for_app", lambda *a, **k: None)
    b = ToolBox(executor, capture=make_shot, sleep=lambda s: None, clock=lambda: 0.0)
    result = b.call("open", {"target": "notepad"})
    assert not result.ok and result.acted  # it did launch something, so look at the screen
    assert "no window came to the front" in result.text and "Look at the screen" in result.text


def test_a_window_up_but_not_in_front_is_reported(executor, monkeypatch):
    from jevdive import windows
    from jevdive.windows import Window

    _launch(executor)
    monkeypatch.setattr(windows, "snapshot", lambda: {})
    monkeypatch.setattr(windows, "foreground", lambda: 1)
    monkeypatch.setattr(windows, "wait_for_app",
                        lambda *a, **k: Window(7, "Untitled - Notepad", 222, focused=False))
    b = ToolBox(executor, capture=make_shot, sleep=lambda s: None)
    result = b.call("open", {"target": "notepad"})
    assert not result.ok and "Click into it before typing" in result.text


def test_a_link_does_not_wait_for_a_window(executor, monkeypatch):
    from jevdive import windows

    opened = _launch(executor, kind="url")
    monkeypatch.setattr(windows, "wait_for_app", lambda *a, **k: pytest.fail("a URL brings up no new window"))
    b = ToolBox(executor, capture=make_shot, sleep=lambda s: None)
    result = b.call("open", {"target": "https://example.com"})
    assert result.ok and result.text == "Opened https://example.com." and opened == ["https://example.com"]


def test_an_app_that_opens_on_another_monitor_is_reported(executor, monkeypatch):
    """The screenshot covers the main display: a window on another monitor is invisible to the agent."""
    from jevdive import windows
    from jevdive.windows import Window

    _launch(executor)
    monkeypatch.setattr(windows, "snapshot", lambda: {})
    monkeypatch.setattr(windows, "foreground", lambda: 1)
    monkeypatch.setattr(windows, "wait_for_app",
                        lambda *a, **k: Window(7, "Untitled - Notepad", 222, 900, 700, 2000, 100, True))
    b = ToolBox(executor, capture=make_shot, sleep=lambda s: None)  # the shot is 200x100 real pixels
    b.look()
    result = b.call("open", {"target": "notepad"})
    assert not result.ok and "screenshot does not show" in result.text


def test_a_key_chord_sent_as_a_string_is_one_press_not_five(executor):
    """`{"keys": "enter"}` used to press e, n, t, e, r - five letters, never Enter."""
    b = box(executor)
    assert b.call("press_keys", {"keys": "enter"}).ok
    assert executor.calls[-1] == ("press", ("enter",))
    b.call("press_keys", {"keys": "ctrl + shift + tab"})
    assert executor.calls[-1] == ("press", ("ctrl", "shift", "tab"))


def test_keys_that_are_not_a_list_are_refused_not_guessed(executor):
    b = box(executor)
    assert not b.call("press_keys", {"keys": {"key": "enter"}}).ok
    assert not b.call("press_keys", {"keys": []}).ok
    assert executor.calls == []


class FakeReader:
    """Lists `listed`; `pressed` records presses; `how` is what a press uses (None: no pattern)."""

    def __init__(self, listed, how="invoke", stale=False):
        self.listed, self.how, self.stale, self.pressed = listed, how, stale, []

    def read(self, screen):
        return list(self.listed)

    def check(self, el):
        if self.stale:
            raise Stale()

    def press(self, el):
        self.pressed.append(el.name)
        return self.how


SEND = Element("button", "Send", True, (800, 600, 840, 640))


def test_press_uses_the_control_itself(executor):
    reader = FakeReader([SEND])
    b = ToolBox(executor, capture=make_shot, sleep=lambda s: None, reader=reader)
    assert b.observe(b.look()) == '#1 button "Send" @410,310'
    result = b.call("press", {"element": 1})
    assert reader.pressed == ["Send"] and executor.calls == []  # no mouse needed
    assert result.acted and "Send" in result.text


def test_press_clicks_a_control_without_a_pattern(executor):
    b = ToolBox(executor, capture=make_shot, sleep=lambda s: None, reader=FakeReader([SEND], how=None))
    b.observe(b.look())
    b.call("press", {"element": 1})
    assert executor.calls == [("click", 820, 620, "left", 1)]


def test_press_refuses_a_control_that_changed_or_was_never_listed(executor):
    b = ToolBox(executor, capture=make_shot, sleep=lambda s: None, reader=FakeReader([SEND], stale=True))
    b.observe(b.look())
    changed = b.call("press", {"element": 1})
    assert not changed.ok and changed.acted  # looks again, for the new list
    assert not b.call("press", {"element": 7}).ok
    assert executor.calls == []


def test_without_a_reader_there_is_no_press_tool(executor):
    b = ToolBox(executor, capture=make_shot, sleep=lambda s: None)
    assert "press" not in {s["function"]["name"] for s in b.schemas()}
    assert b.observe(b.look()) == ""


def test_type_into_a_listed_field_focuses_it_first(executor):
    order = []

    class Reader(FakeReader):
        def focus(self, el):
            order.append(("focus", el.name))

    executor.type_text = lambda text: order.append(("type", text))
    b = ToolBox(executor, capture=make_shot, sleep=lambda s: None, reader=Reader([Element("field", "To", True, (0, 0, 90, 20))]))
    b.observe(b.look())
    b.call("type_text", {"element": 1, "text": "sam@example.com"})
    assert order == [("focus", "To"), ("type", "sam@example.com")]
