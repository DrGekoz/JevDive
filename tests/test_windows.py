"""Top-level windows: finding the window a launch produced, and bringing it to the front.

These tests drive the fake window lists only - no real window is enumerated or moved, so they run
on any machine, including the Linux CI runner where the module reports nothing at all.
"""

import pytest

from conftest import FakeTime

from jevdive import windows
from jevdive.windows import Window, wait_for_app


def frames(*states):
    """An `enumerate_windows` that plays back `states`, staying on the last one."""
    calls = {"n": 0}

    def enumerate_windows():
        state = states[min(calls["n"], len(states) - 1)]
        calls["n"] += 1
        return list(state)

    return enumerate_windows


OLD = Window(1, "notes.txt - Notepad++", 100, 1200, 800)


def app(handle, title, pid=222, width=600, height=400):
    return Window(handle, title, pid, width, height)


@pytest.fixture
def clock():
    return FakeTime()


@pytest.fixture(autouse=True)
def windows_supported(monkeypatch, request):
    """`wait_for_app` returns None off Windows: stand the platform up for the fake-window tests.

    test_nothing_is_enumerated_off_windows is the one that wants the real answer.
    """
    if request.node.name != "test_nothing_is_enumerated_off_windows":
        monkeypatch.setattr(windows, "supported", lambda: True)


def test_a_new_window_is_found_and_brought_to_the_front(monkeypatch, clock):
    before = {OLD.handle: OLD}
    monkeypatch.setattr(windows, "enumerate_windows", frames([OLD], [OLD, app(7, "Untitled - Notepad")]))
    monkeypatch.setattr(windows, "foreground", lambda: OLD.handle)
    moved = []
    monkeypatch.setattr(windows, "activate", lambda handle: moved.append(handle) or True)
    window = wait_for_app(before, OLD.handle, seconds=3, name="notepad", clock=clock.clock, sleep=clock.sleep)
    assert window is not None and window.handle == 7
    assert window.focused is True and moved == [7]


def test_the_apps_own_window_wins_over_its_splash(monkeypatch, clock):
    before = {OLD.handle: OLD}
    splash, main = app(8, "Loading Notepad", width=200, height=120), app(9, "Untitled - Notepad")
    monkeypatch.setattr(windows, "enumerate_windows", frames([OLD], [OLD, splash, main]))
    monkeypatch.setattr(windows, "foreground", lambda: OLD.handle)
    monkeypatch.setattr(windows, "activate", lambda handle: True)
    assert wait_for_app(before, OLD.handle, seconds=3, clock=clock.clock, sleep=clock.sleep).handle == 9


def test_an_app_that_was_already_open_only_comes_forward(monkeypatch, clock):
    chrome, calc = app(1, "New Tab - Google Chrome", 100, 1200, 800), app(5, "Calculator", 300, 320, 420)
    monkeypatch.setattr(windows, "enumerate_windows", frames([chrome, calc]))
    monkeypatch.setattr(windows, "foreground", lambda: calc.handle)  # the launch focused the open app
    moved = []
    monkeypatch.setattr(windows, "activate", lambda handle: moved.append(handle) or True)
    window = wait_for_app({chrome.handle: chrome, calc.handle: calc}, chrome.handle, seconds=3,
                          name="calculator", clock=clock.clock, sleep=clock.sleep)
    assert window is not None and window.handle == calc.handle and moved == [calc.handle]


def test_a_window_that_never_comes_forward_is_reported_not_assumed(monkeypatch, clock):
    before = {OLD.handle: OLD}
    monkeypatch.setattr(windows, "enumerate_windows", frames([OLD]))
    monkeypatch.setattr(windows, "foreground", lambda: OLD.handle)
    monkeypatch.setattr(windows, "activate", lambda handle: True)
    assert wait_for_app(before, OLD.handle, seconds=3, name="notepad", clock=clock.clock,
                        sleep=clock.sleep) is None
    assert 3.0 <= clock.now < 3.2  # it waited the whole time before giving up


def test_an_app_already_in_front_counts_as_opened(monkeypatch, clock):
    calc = app(5, "Calculator", 300, 320, 420)
    monkeypatch.setattr(windows, "enumerate_windows", frames([calc]))
    monkeypatch.setattr(windows, "foreground", lambda: calc.handle)  # nothing changed at all
    monkeypatch.setattr(windows, "activate", lambda handle: True)
    window = wait_for_app({calc.handle: calc}, calc.handle, seconds=3, name="calculator",
                          clock=clock.clock, sleep=clock.sleep)
    assert window is not None and window.handle == calc.handle


def test_a_window_windows_will_not_focus_is_marked(monkeypatch, clock):
    before = {OLD.handle: OLD}
    monkeypatch.setattr(windows, "enumerate_windows", frames([OLD], [OLD, app(7, "Untitled - Notepad")]))
    monkeypatch.setattr(windows, "foreground", lambda: OLD.handle)
    monkeypatch.setattr(windows, "activate", lambda handle: False)
    window = wait_for_app(before, OLD.handle, seconds=3, name="notepad", clock=clock.clock, sleep=clock.sleep)
    assert window is not None and window.handle == 7 and window.focused is False


def test_nothing_is_enumerated_off_windows(monkeypatch):
    monkeypatch.setattr(windows.sys, "platform", "linux")
    assert windows.enumerate_windows() == []
    assert windows.foreground() is None
    assert windows.activate(5) is False
    assert wait_for_app({}, None, seconds=1) is None


def test_our_own_windows_are_never_the_launched_app(monkeypatch):
    """The bar and the engine are ours: their windows must not be mistaken for the app."""
    ours = {windows.os.getpid(), windows.os.getppid()}
    monkeypatch.setenv("JEVDIVE_SHELL_PID", "4242")
    ours.add(4242)
    assert ours <= windows._ours()
    assert windows._names("Untitled - Notepad", "notepad")
    assert windows._names("Calculator", "Calculator.exe")
    assert not windows._names("notes.txt - Notepad++", "notepad")  # a different editor is not Notepad
    assert not windows._names("Settings", "calculator")
