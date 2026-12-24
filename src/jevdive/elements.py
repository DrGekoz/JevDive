"""The controls on screen, read through Windows UI Automation.

The model gets a numbered list of the foreground window's buttons, fields, links
and the like next to each screenshot (`#4 button "Send" @812,640`), and can act
on a control by its number instead of guessing pixels. One cross-process call
(ElementFromHandleBuildCache with a subtree cache request) brings back the whole
tree with every property needed, so reading even a large app costs about 0.1 s.

Privacy: only the foreground window's own process is read, nothing of a password
field or anything inside one, and only controls the screenshot shows.
"""

from __future__ import annotations

import logging
import os
import re
import sys
import threading
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger("jevdive.elements")

MAX_ELEMENTS = 150  # what one prompt carries
MAX_NODES = 3000  # what one read walks
MAX_DEPTH = 40
MAX_TEXT = 60

# UIA_*ControlTypeId -> the role the model reads.
ROLES = {
    50000: "button", 50031: "button", 50004: "field", 50030: "document", 50005: "link", 50019: "tab",
    50011: "menuitem", 50029: "cell", 50007: "row", 50024: "row", 50002: "checkbox", 50013: "radio",
    50003: "combobox", 50015: "slider", 50016: "slider",
}
FIELDS = {"field", "combobox", "document"}

# UIA_*PropertyId values the one cache request holds.
BOUNDING_RECTANGLE, PROCESS_ID, CONTROL_TYPE, NAME, IS_ENABLED, AUTOMATION_ID, IS_PASSWORD = (
    30001, 30002, 30003, 30005, 30010, 30011, 30019)
CACHED = (BOUNDING_RECTANGLE, PROCESS_ID, CONTROL_TYPE, NAME, IS_ENABLED, AUTOMATION_ID, IS_PASSWORD)


@dataclass
class Node:
    """One UI Automation element as read, before any filtering."""

    control_type: int
    name: str
    automation_id: str
    enabled: bool
    password: bool
    pid: int
    rect: tuple[int, int, int, int]  # left, top, right, bottom in screen pixels
    children: list["Node"] = field(default_factory=list)
    live: Any = None  # the IUIAutomationElement, to act on


@dataclass
class Element:
    role: str
    name: str
    enabled: bool
    rect: tuple[int, int, int, int]
    live: Any = field(default=None, compare=False, repr=False)

    @property
    def center(self) -> tuple[int, int]:
        left, top, right, bottom = self.rect
        return (left + right) // 2, (top + bottom) // 2


def _text(value: str) -> str:
    return " ".join(str(value or "").split())[:MAX_TEXT]


def flatten(root: Node, pid: int, screen: tuple[int, int, int, int]) -> list[Element]:
    """The controls worth listing, in reading order: in `pid`, on `screen`, with a size, never a password field
    or anything inside one."""
    out: list[Element] = []
    stack = [root]
    while stack and len(out) < MAX_ELEMENTS:
        node = stack.pop()
        if node.password or node.pid != pid:
            continue
        stack.extend(reversed(node.children))
        role = ROLES.get(node.control_type)
        left, top, right, bottom = node.rect
        cx, cy = (left + right) // 2, (top + bottom) // 2
        visible = right > left and bottom > top and screen[0] <= cx < screen[2] and screen[1] <= cy < screen[3]
        name = _text(node.name) or _text(node.automation_id)
        if role and visible and (name or role in FIELDS):
            out.append(Element(role, name, node.enabled, node.rect, node.live))
    return out


def lines(elements: list[Element], shot, relative: bool = False) -> str:
    """The list as the model reads it, with each control's centre in screenshot pixels, or from 0 to 1000
    across the screenshot for a model that counts that way."""
    across, down = (1000 / shot.width, 1000 / shot.height) if relative else (1, 1)
    rows = []
    for n, el in enumerate(elements, 1):
        x, y = el.center
        sx, sy = round((x - shot.left) / shot.scale * across), round((y - shot.top) / shot.scale * down)
        name = f' "{el.name}"' if el.name else ""
        # Qwen3-VL copies the way it reads a position: after "@617,978" it calls click with {"x": 617, 978}.
        at = f'{{"x": {sx}, "y": {sy}}}' if relative else f"@{sx},{sy}"
        rows.append(f"#{n} {el.role}{name} {at}" + ("" if el.enabled else " (disabled)"))
    return "\n".join(rows)


SAID = re.compile(r"^(?:please\s+)?(?:click|press|tap|hit|select|choose|open|go to|switch to)(?:\s+on)?(?:\s+the)?\s+"
                  r"(?P<name>.+?)(?:\s+(?:button|link|tab|menu|menu item|item|option|checkbox|box))?[\s.!]*$", re.I)
SHORTCUT = re.compile(r"\s*\([^)]*\)\s*$")  # "Go Back (Alt+LeftArrow)": the part in brackets is not its name


def _plain(name: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", SHORTCUT.sub("", name).lower()).split())


def match(said: str, elements: list[Element]) -> Element | None:
    """The one enabled control a request like "click Save" or "open the File menu" names, if exactly one."""
    m = SAID.match(said.strip())
    if not m:
        return None
    name = _plain(m["name"])
    found = {el.center: el for el in elements if el.enabled and el.name and _plain(el.name) == name}
    return next(iter(found.values())) if len(found) == 1 else None


def describe(el: Element) -> str:
    return f'{el.role} "{el.name}"' if el.name else el.role


# UIA_*PatternId values used to act.
INVOKE, EXPAND_COLLAPSE, SELECTION_ITEM, TOGGLE = 10000, 10005, 10010, 10015
PRESS_TIMEOUT = 2.0  # a button that opens a modal dialog can hold Invoke until the dialog closes


class Stale(Exception):
    """The control changed or went away since the list was read."""


class Reader:
    """Reads the foreground window's controls, and presses them, through UI Automation (Windows only).

    COM objects belong to the thread that made them, and every task runs on a thread of its own,
    so each thread gets its own automation object, in the multithreaded apartment.
    """

    def __init__(self) -> None:
        from comtypes.client import GetModule

        self.mod = GetModule("UIAutomationCore.dll")
        self._local = threading.local()
        self._state()  # fail here, not in the first task, when UI Automation is missing

    def _state(self):
        local = self._local
        if not hasattr(local, "uia"):
            import comtypes
            from comtypes.client import CreateObject

            try:
                comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
            except OSError:  # this thread already joined COM some other way; that works too
                pass
            local.uia = CreateObject(self.mod.CUIAutomation, interface=self.mod.IUIAutomation)
            local.cache = local.uia.CreateCacheRequest()
            for prop in CACHED:
                local.cache.AddProperty(prop)
            local.cache.TreeScope = self.mod.TreeScope_Subtree
            local.cache.TreeFilter = local.uia.ControlViewCondition
        return local.uia, local.cache

    def read(self, screen: tuple[int, int, int, int], hwnd: int | None = None) -> list[Element]:
        """The controls of window `hwnd`, or of the foreground window."""
        import ctypes

        hwnd = hwnd or ctypes.windll.user32.GetForegroundWindow()
        if not hwnd:
            return []
        listed = self._read_window(int(hwnd), screen)
        if listed:
            return listed
        # A packaged (UWP) app is hosted in a frame window owned by another process, so the frame
        # itself lists nothing: read the app's own window instead. Same rule for anything that
        # answers no controls at all - the app's window lists what the frame could not.
        app = app_window(int(hwnd))
        return self._read_window(app, screen) if app != int(hwnd) else []

    def _read_window(self, hwnd: int, screen: tuple[int, int, int, int]) -> list[Element]:
        import ctypes

        pid = ctypes.c_ulong()
        ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in (os.getpid(), os.getppid()):  # JevDive's own window
            return []
        uia, cache = self._state()
        root = uia.ElementFromHandleBuildCache(hwnd, cache)
        budget = [MAX_NODES]
        return flatten(self._node(root, 0, budget), pid.value, screen)

    def _node(self, e, depth: int, budget: list[int]) -> Node:
        budget[0] -= 1
        r = e.CachedBoundingRectangle
        node = Node(e.CachedControlType, e.CachedName or "", e.CachedAutomationId or "", bool(e.CachedIsEnabled),
                    bool(e.CachedIsPassword), e.CachedProcessId, (r.left, r.top, r.right, r.bottom), live=e)
        if node.password or depth >= MAX_DEPTH:
            return node
        kids = e.GetCachedChildren()
        for i in range(kids.Length if kids else 0):
            if budget[0] <= 0:
                break
            node.children.append(self._node(kids.GetElement(i), depth + 1, budget))
        return node

    def check(self, el: Element) -> None:
        """Raise Stale unless the control is still there, with the same name, where the list said."""
        try:
            r = el.live.CurrentBoundingRectangle
            name = _text(el.live.CurrentName)
        except Exception:
            raise Stale() from None
        if (r.left, r.top, r.right, r.bottom) != el.rect or (el.name and name and name != el.name):
            raise Stale()

    def focus(self, el: Element) -> None:
        el.live.SetFocus()

    def press(self, el: Element) -> str | None:
        """Press the control the way it is meant to be used; None when it has no such way (click it then)."""
        mod = self.mod
        for pattern, interface, how in ((INVOKE, mod.IUIAutomationInvokePattern, "Invoke"),
                                        (TOGGLE, mod.IUIAutomationTogglePattern, "Toggle"),
                                        (SELECTION_ITEM, mod.IUIAutomationSelectionItemPattern, "Select"),
                                        (EXPAND_COLLAPSE, mod.IUIAutomationExpandCollapsePattern, None)):
            found = el.live.GetCurrentPattern(pattern)
            if not found:
                continue
            control = found.QueryInterface(interface)
            if how is None:  # open it when closed, close it when open
                how = "Expand" if control.CurrentExpandCollapseState == 0 else "Collapse"
            _within(getattr(control, how), PRESS_TIMEOUT)
            return how.lower()
        if el.role in FIELDS:
            self.focus(el)
            return "focus"
        return None


def _within(fn, seconds: float) -> None:
    """Run fn, but stop waiting after `seconds`: it has taken effect by then, it is only slow to return."""
    errors: list[BaseException] = []

    def run() -> None:
        import comtypes

        try:
            comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
        except OSError:
            pass
        try:
            fn()
        except BaseException as e:  # reported to the caller below
            errors.append(e)

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(seconds)
    if errors:
        raise errors[0]


FRAME_HOSTS = ("ApplicationFrameWindow",)  # a packaged (UWP) app's window: owned by ApplicationFrameHost.exe
APP_WINDOW_CLASSES = ("Windows.UI.Core.CoreWindow",)  # the app's own window inside that frame


def _win32():
    import sys

    return sys.platform == "win32"


def _window_class(hwnd: int) -> str:
    if not _win32():
        return ""
    import ctypes

    buffer = ctypes.create_unicode_buffer(256)
    ctypes.windll.user32.GetClassNameW(int(hwnd), buffer, 256)
    return buffer.value


def _title(hwnd: int) -> str:
    if not _win32():
        return ""
    import ctypes

    buffer = ctypes.create_unicode_buffer(512)
    ctypes.windll.user32.GetWindowTextW(int(hwnd), buffer, 512)
    return " ".join(buffer.value.split())


def _enumerated(parent: int | None) -> list[int]:
    """The handles of the top-level windows, or of `parent`'s child windows."""
    if not _win32():
        return []
    import ctypes
    from ctypes import wintypes

    handles: list[int] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(hwnd, _lparam):  # noqa: ANN001 - the ctypes callback signature
        handles.append(int(hwnd))
        return True

    user32 = ctypes.windll.user32
    if parent is None:
        user32.EnumWindows(visit, 0)
    else:
        user32.EnumChildWindows(int(parent), visit, 0)
    return handles


def _child_windows(hwnd: int) -> list[int]:
    return _enumerated(int(hwnd))


def _top_level_windows() -> list[int]:
    return _enumerated(None)


def app_window(hwnd: int, class_name=None, children=None, top_level=None, title=None) -> int:
    """The window whose controls to read for a foreground window: the app's own, inside a UWP frame.

    Only the frame's own process may be read, and a UWP app's controls belong to the app, not to
    the frame's host process - so the frame window lists nothing at all. The app's window is a
    child of the frame, or (when it is a window of its own) the one with the frame's title.
    """
    class_name = class_name or _window_class
    children = children or _child_windows
    top_level = top_level or _top_level_windows
    title = title or _title
    if class_name(hwnd) not in FRAME_HOSTS:
        return hwnd
    for child in children(hwnd):
        if class_name(child) in APP_WINDOW_CLASSES:
            return child
    wanted = title(hwnd)
    if wanted:
        for other in top_level():
            if other != hwnd and class_name(other) in APP_WINDOW_CLASSES and title(other) == wanted:
                return other
    return hwnd


def primary_screen() -> tuple[int, int, int, int]:
    """The primary display in physical pixels, as the screenshots show it."""
    import ctypes

    metrics = ctypes.windll.user32.GetSystemMetrics
    return 0, 0, metrics(0), metrics(1)


def make_reader() -> Reader | None:
    """A reader on Windows with comtypes installed; None elsewhere, and the model works from pixels alone."""
    if sys.platform != "win32":
        return None
    try:
        return Reader()
    except Exception:
        log.warning("UI Automation is not available; the model works from the screenshot alone", exc_info=True)
        return None
