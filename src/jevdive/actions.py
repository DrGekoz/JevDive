"""Mouse and keyboard control.

Every call goes through `Executor`, which also records where the agent last put
the cursor and when it was last busy. The interrupt monitor uses that to tell
the user's own mouse movement apart from the agent's.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import threading
import time
import webbrowser

SAFE_SCHEMES = ("http://", "https://", "mailto:")
SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
WINDOWS_DRIVE_RE = re.compile(r"^[a-zA-Z]:[\\/]")

KEY_ALIASES = {
    "control": "ctrl",
    "cmd": "command",
    "meta": "win" if sys.platform == "win32" else "command",
    "super": "win",
    "option": "alt",
    "return": "enter",
    "escape": "esc",
    "del": "delete",
    "page_up": "pageup",
    "page_down": "pagedown",
    "arrowup": "up",
    "arrowdown": "down",
    "arrowleft": "left",
    "arrowright": "right",
}


def normalize_keys(keys: list[str]) -> list[str]:
    out = []
    for k in keys:
        k = k.strip().lower().replace(" ", "")
        if k in ("mod", "primary"):
            k = "command" if sys.platform == "darwin" else "ctrl"
        out.append(KEY_ALIASES.get(k, k))
    return out


class Executor:
    def __init__(self, mouse_speed: float = 0.15):
        self.mouse_speed = mouse_speed
        self.last_pos: tuple[int, int] | None = None
        self.busy_until = 0.0
        self._lock = threading.Lock()

    def _gui(self):
        import pyautogui

        pyautogui.FAILSAFE = True  # slam the mouse into a corner to abort
        pyautogui.PAUSE = 0.03
        return pyautogui

    def _mark(self, x: int | None = None, y: int | None = None, extra: float = 0.25) -> None:
        if x is not None and y is not None:
            self.last_pos = (x, y)
        self.busy_until = time.monotonic() + extra

    def agent_is_busy(self) -> bool:
        return time.monotonic() < self.busy_until

    def cursor(self) -> tuple[int, int]:
        p = self._gui().position()
        return int(p[0]), int(p[1])

    def move(self, x: int, y: int) -> None:
        with self._lock:
            self._mark(x, y, self.mouse_speed + 0.3)
            self._gui().moveTo(x, y, duration=self.mouse_speed)
            self._mark(x, y)

    def click(self, x: int, y: int, button: str = "left", clicks: int = 1) -> None:
        with self._lock:
            self._mark(x, y, self.mouse_speed + 0.5)
            g = self._gui()
            g.moveTo(x, y, duration=self.mouse_speed)
            g.click(x, y, clicks=clicks, interval=0.06, button=button)
            self._mark(x, y)

    def drag(self, x1: int, y1: int, x2: int, y2: int) -> None:
        with self._lock:
            self._mark(x1, y1, self.mouse_speed + 1.2)
            g = self._gui()
            g.moveTo(x1, y1, duration=self.mouse_speed)
            g.dragTo(x2, y2, duration=max(self.mouse_speed, 0.3), button="left")
            self._mark(x2, y2)

    def scroll(self, amount: int, x: int | None = None, y: int | None = None) -> None:
        with self._lock:
            self._mark(x, y, 0.6)
            g = self._gui()
            if x is not None and y is not None:
                g.moveTo(x, y, duration=self.mouse_speed)
            g.scroll(amount)
            self._mark(x, y)

    def type_text(self, text: str) -> None:
        with self._lock:
            self._mark(extra=0.5 + len(text) * 0.01)
            g = self._gui()
            if text.isascii():
                g.write(text, interval=0.005)
            else:
                # pyautogui.write is ASCII-only; paste anything else.
                import pyperclip

                old = _safe_paste()
                pyperclip.copy(text)
                g.hotkey("command" if sys.platform == "darwin" else "ctrl", "v")
                time.sleep(0.1)
                if old is not None:
                    pyperclip.copy(old)
            self._mark()

    def press(self, keys: list[str]) -> None:
        with self._lock:
            self._mark(extra=0.4)
            keys = normalize_keys(keys)
            g = self._gui()
            if len(keys) == 1:
                g.press(keys[0])
            else:
                g.hotkey(*keys)
            self._mark()

    def start(self, target) -> None:
        """Open one of JevDive's own fixed targets: a settings page, a folder, a shell folder.

        Only the constants in commands.ACTIONS reach this - never the user's words - so the
        URL-scheme guard in open() does not apply: ms-settings: pages and shell: folders are
        the point.
        """
        with self._lock:
            self._mark(extra=0.6)
            if isinstance(target, (list, tuple)):
                subprocess.Popen(list(target))
            elif sys.platform == "win32":
                os.startfile(os.path.expandvars(target))  # type: ignore[attr-defined]
            else:
                subprocess.Popen(["open", os.path.expandvars(target)])
            self._mark()

    def open(self, target: str) -> str:
        """Start `target` and say what was started: "url", "app" (an app we resolved) or "file".

        The caller needs that because only an app brings up a window to wait for and focus.
        """
        target = target.strip()
        if SCHEME_RE.match(target) and not WINDOWS_DRIVE_RE.match(target):
            # Only web links: other schemes (ms-*, file:, javascript:, ...) reach
            # arbitrary OS protocol handlers.
            if not target.lower().startswith(SAFE_SCHEMES):
                raise ValueError(f"refusing to open URL scheme: {target.split(':', 1)[0]}")
            webbrowser.open(target)
            return "url"
        if sys.platform == "win32":
            app = not os.path.exists(target)
            if app:
                from jevdive import apps

                found = apps.find(target)
                if found is None:  # never guess: a wrong app is worse than asking
                    raise ValueError(f"no app called {target!r} on this PC")
                target = found
            os.startfile(target)  # type: ignore[attr-defined]
            return "app" if app else "file"
        if sys.platform == "darwin":
            if target.lower().endswith(".app") or not os.path.exists(target):
                subprocess.run(["open", "-a", target], check=True, timeout=5)
                return "app"
            subprocess.Popen(["open", target])
            return "file"
        subprocess.Popen(["xdg-open", target])
        return "file"


def _safe_paste() -> str | None:
    try:
        import pyperclip

        return pyperclip.paste()
    except Exception:
        return None
