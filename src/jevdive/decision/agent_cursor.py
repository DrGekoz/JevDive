"""The visible second pointer: cua-driver's session-scoped agent cursor.

A driver session owns one cursor overlay (theme ``cua.default``). ``set_agent_cursor_enabled``
shows it and ``move_cursor`` moves it; a click, double click, right click or drag that carries the
same ``session`` makes the driver glide the cursor to its target itself, so the decision model's
choice is what the cursor points at. The overlay never touches the real OS pointer: only
``move_cursor`` with ``scope: "desktop"`` does, and this module never sends that.
"""

from __future__ import annotations

from typing import Any, Mapping

# Tools whose target the agent cursor should visibly travel to.
POINTER_TOOLS = frozenset({"click", "double_click", "right_click", "drag", "move_cursor"})
# Scope that moves the overlay only. "desktop" moves the user's real pointer and is never used.
OVERLAY_SCOPE = "window"


class AgentCursor:
    """Shows the session cursor once and keeps the session label on every driver call."""

    def __init__(self, driver: Any, session: str = "jevdive") -> None:
        self.driver = driver
        self.session = session
        self.shown = False

    def _tools(self) -> Mapping[str, Any]:
        return getattr(self.driver, "tools", None) or {}

    def _has(self, tool: str) -> bool:
        return bool(self.session) and tool in self._tools()

    def properties(self, tool: str) -> Mapping[str, Any]:
        """The input schema properties the driver advertises for one tool."""
        schema = (self._tools().get(tool) or {}).get("inputSchema") or {}
        props = schema.get("properties")
        return props if isinstance(props, Mapping) else {}

    def show(self) -> bool:
        """Make sure the session and its cursor exist. Fail-quiet when the driver lacks the tools."""
        if self.shown:
            return True
        if not (self._has("start_session") and self._has("set_agent_cursor_enabled")):
            return False
        try:
            self.driver.call("start_session", {"session": self.session}, timeout=15.0)
            self.driver.call("set_agent_cursor_enabled", {"session": self.session, "enabled": True}, timeout=15.0)
        except Exception:
            return False
        self.shown = True
        return True

    def move(self, x: int, y: int) -> bool:
        """Glide the overlay cursor to a screen point. Never the real pointer."""
        if not self._has("move_cursor"):
            return False
        try:
            self.driver.call(
                "move_cursor",
                {"session": self.session, "x": int(x), "y": int(y), "scope": OVERLAY_SCOPE},
                timeout=15.0,
            )
        except Exception:
            return False
        return True

    def hide(self) -> None:
        """Hide the overlay when the run is over; the driver also hides it on its own when idle."""
        if not self.shown or not self._has("set_agent_cursor_enabled"):
            return
        try:
            self.driver.call("set_agent_cursor_enabled", {"session": self.session, "enabled": False}, timeout=15.0)
        except Exception:
            pass
        self.shown = False

    def args_for(self, tool: str, args: Mapping[str, Any]) -> dict[str, Any]:
        """The dispatch arguments: the candidate's own, plus the session label where the tool takes one."""
        out = dict(args)
        if self.session and "session" in self.properties(tool) and "session" not in out:
            out["session"] = self.session
        return out

    def prepare(self, tool: str) -> None:
        """Before a pointer action: make sure the visible cursor exists so the driver can glide it."""
        if tool in POINTER_TOOLS:
            self.show()
