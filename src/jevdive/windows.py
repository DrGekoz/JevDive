"""Top-level windows: the one a launch produced, and putting it in front.

The shell decides where a new window lands. When JevDive is not the foreground
process - an engine started by the desktop shell, or `jevdive run` from a console -
Windows starts the app but leaves its window behind whatever has the keyboard.
The agent works from screenshots and types into the focused window, so a window it
cannot see is a window it cannot use: after a launch we wait for the new window and
bring it to the front before saying the app is open.

Nothing here touches a window's contents; that stays in `elements.py`.
"""

from __future__ import annotations

import os
import sys
import time
from dataclasses import dataclass, replace

POLL = 0.05  # how often to look for the window while an app starts
MIN_WIDTH, MIN_HEIGHT = 80, 60  # smaller than this is a toolbar or a tray popup, not an app
GW_OWNER = 4
SW_RESTORE = 9


@dataclass(frozen=True)
class Window:
    handle: int
    title: str
    pid: int
    width: int = 0
    height: int = 0
    left: int = 0
    top: int = 0
    focused: bool = False  # in front after activate() tried to put it there

    @property
    def rect(self) -> tuple[int, int, int, int]:
        return self.left, self.top, self.left + self.width, self.top + self.height


def supported() -> bool:
    return sys.platform == "win32"


def _ours() -> set[int]:
    """This engine's own processes, and the desktop shell's: never mistaken for the launched app."""
    pids = {os.getpid(), os.getppid()}
    shell = str(os.environ.get("JEVDIVE_SHELL_PID") or "")
    if shell.isdigit():
        pids.add(int(shell))
    return pids


def _user32():
    import ctypes

    return ctypes.windll.user32


def enumerate_windows() -> list[Window]:
    """Visible top-level windows with a title and a size: what a user would call an open app."""
    if not supported():
        return []
    import ctypes
    from ctypes import wintypes

    user32 = _user32()
    ours = _ours()
    found: list[Window] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(hwnd, _lparam):  # noqa: ANN001 - the ctypes callback signature
        try:
            if not user32.IsWindowVisible(hwnd):
                return True
            if user32.GetWindow(hwnd, GW_OWNER):  # a dialog or popup of another window
                return True
            title_buffer = ctypes.create_unicode_buffer(512)
            user32.GetWindowTextW(hwnd, title_buffer, 512)
            title = " ".join(title_buffer.value.split())
            if not title:
                return True
            pid = ctypes.c_ulong(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value in ours:
                return True
            rect = wintypes.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(rect))
            width, height = rect.right - rect.left, rect.bottom - rect.top
            if width < MIN_WIDTH or height < MIN_HEIGHT:
                return True
            found.append(Window(int(hwnd), title[:120], int(pid.value), width, height, rect.left, rect.top))
        except Exception:  # one odd window must not stop the enumeration
            pass
        return True

    user32.EnumWindows(visit, 0)
    return found


def snapshot() -> dict[int, Window]:
    """What is on screen now, to diff against after a launch."""
    return {window.handle: window for window in enumerate_windows()}


def foreground() -> int | None:
    if not supported():
        return None
    return int(_user32().GetForegroundWindow()) or None


def activate(handle: int, *, user32=None) -> bool:
    """Put the window in front and give it the keyboard, working around Windows' foreground lock.

    A process that is not the foreground one may not call `SetForegroundWindow` on itself;
    attaching the calling thread's input to the foreground thread's (and the target's) lifts that
    restriction for the moment of the call.
    """
    if not supported() and user32 is None:
        return False
    user32 = user32 or _user32()
    import ctypes

    handle = int(handle)
    try:
        user32.ShowWindow(handle, SW_RESTORE)  # also un-minimises
        if user32.GetForegroundWindow() == handle:
            return True
        current = user32.GetForegroundWindow()
        this_thread = ctypes.windll.kernel32.GetCurrentThreadId()
        threads = [t for t in (user32.GetWindowThreadProcessId(current, None) if current else 0,
                               user32.GetWindowThreadProcessId(handle, None)) if t and t != this_thread]
        attached = []
        for thread in threads:
            if user32.AttachThreadInput(this_thread, thread, True):
                attached.append(thread)
        try:
            user32.BringWindowToTop(handle)
            user32.SetForegroundWindow(handle)
            user32.SetFocus(handle)
        finally:
            for thread in attached:
                user32.AttachThreadInput(this_thread, thread, False)
        if user32.GetForegroundWindow() != handle:  # the last resort Windows keeps for itself
            user32.SwitchToThisWindow(handle, True)
    except Exception:
        return False
    return user32.GetForegroundWindow() == handle


def _names(title: str, name: str) -> bool:
    """True when the window is called that: "Untitled - Notepad" is notepad; "Notepad++" is not.

    Only the window's own name counts - the part after the last " - " - and whole words are
    compared, so "notes.txt - Notepad++" never passes for notepad.
    """
    wanted = name.strip().lower().removesuffix(".exe").split()
    words = title.lower().rsplit(" - ", 1)[-1].split()
    return bool(wanted) and all(word in words for word in wanted)


def _front(window: Window) -> Window:
    return replace(window, focused=activate(window.handle))


def wait_for_app(
    before: dict[int, Window],
    before_foreground: int | None,
    *,
    seconds: float,
    name: str = "",
    clock=time.monotonic,
    sleep=time.sleep,
) -> Window | None:
    """The window a launch put in front, or None when nothing came forward in `seconds`.

    `before` is the snapshot taken just before the launch. A new window is the usual answer;
    an app that is already open only comes to the front, and one that already had the focus
    is recognised by its title.
    """
    if not supported():
        return None
    start = clock()
    while True:
        current = enumerate_windows()
        fresh = [w for w in current if w.handle not in before and w.handle != before_foreground]
        if fresh:  # the biggest new window is the app's own, not its splash or its tool window
            return _front(max(fresh, key=lambda w: w.width * w.height))
        handle = foreground()
        visible = next((w for w in current if w.handle == handle), None)
        if visible is not None and handle != before_foreground:
            return _front(visible)  # an app that was already open came forward
        if visible is not None and name and _names(visible.title, name):
            return _front(visible)  # it was already in front: open changed nothing
        if clock() - start >= seconds:
            return None
        sleep(POLL)
