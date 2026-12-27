"""The visible second pointer: the decision runner carries the session so cua-driver draws its cursor."""

from __future__ import annotations

from jevdive.decision import DecisionRunner
from jevdive.decision.agent_cursor import POINTER_TOOLS, AgentCursor

from test_decision import FakeDriver, Scripted, picks, state

TOOLS = {
    "start_session": {"inputSchema": {"properties": {"session": {"type": "string"}}}},
    "set_agent_cursor_enabled": {
        "inputSchema": {"properties": {"session": {"type": "string"}, "enabled": {"type": "boolean"}}}
    },
    "move_cursor": {"inputSchema": {"properties": {"session": {}, "x": {}, "y": {}, "scope": {}}}},
    "get_window_state": {"inputSchema": {"properties": {"session": {}, "pid": {}, "window_id": {}}}},
    "click": {
        "inputSchema": {
            "properties": {"session": {}, "pid": {}, "window_id": {}, "element_token": {}, "delivery_mode": {}}
        }
    },
}


class CursorDriver(FakeDriver):
    """cua-driver with the session cursor tools advertised."""

    tools = TOOLS

    def call(self, name, arguments=None, timeout=60.0):
        args = dict(arguments or {})
        if name in {"start_session", "set_agent_cursor_enabled", "move_cursor"}:
            self.calls.append((name, args))
            if name == "start_session":
                return {"active": True, "session": args.get("session")}
            if name == "set_agent_cursor_enabled":
                return {"enabled": args.get("enabled"), "session": args.get("session")}
            return {"summary": f"Agent cursor moved to ({args.get('x')}, {args.get('y')})."}
        return super().call(name, arguments, timeout)

    def named(self, name):
        return [args for tool, args in self.calls if tool == name]


def test_a_pointer_decision_shows_the_cursor_and_carries_the_session_to_the_click():
    driver = CursorDriver(
        state("s00000001", [("Text", "Display is 0"), ("Button", "Seven"), ("Button", "Eight")]),
        state("s00000002", [("Text", "Display is 7"), ("Button", "Seven"), ("Button", "Eight")]),
    )
    runner = DecisionRunner(driver, Scripted(picks("ax:button:seven")))
    result = runner.run("Press the Seven button", 10, 20)
    assert result.outcome == "verified"
    assert driver.named("start_session") == [{"session": "jevdive"}]
    assert driver.named("set_agent_cursor_enabled")[0] == {"session": "jevdive", "enabled": True}
    assert driver.named("click")[0]["session"] == "jevdive"  # the driver glides the cursor to the control
    assert driver.named("set_agent_cursor_enabled")[-1] == {"session": "jevdive", "enabled": False}  # hidden after


def test_no_cursor_tools_means_no_cursor_calls_and_no_session_argument():
    driver = FakeDriver(
        state("s00000001", [("Text", "Display is 0"), ("Button", "Seven")]),
        state("s00000002", [("Text", "Display is 7"), ("Button", "Seven")]),
    )
    runner = DecisionRunner(driver, Scripted(picks("ax:button:seven")))
    assert runner.run("Press the Seven button", 10, 20).outcome == "verified"
    assert [name for name, _ in driver.calls] == ["get_window_state", "click", "get_window_state"]
    assert "session" not in driver.clicks[0]


def test_a_keyboard_decision_never_shows_the_cursor():
    driver = CursorDriver(state("s00000001", [("Button", "Seven")]))
    runner = DecisionRunner(driver, Scripted(picks("reobserve")), max_steps=1, press=lambda keys: None)
    runner.run("Press the Seven button", 10, 20)
    assert driver.named("start_session") == []


def test_the_session_is_only_added_where_the_driver_takes_one():
    cursor = AgentCursor(DummyDriver(), "jevdive")
    assert cursor.args_for("click", {"element_token": "s1:0"})["session"] == "jevdive"
    assert "session" not in cursor.args_for("verify_state", {"pid": 1})  # not in that tool's schema
    assert cursor.args_for("click", {"session": "other"})["session"] == "other"  # an explicit label wins


class DummyDriver:
    tools = TOOLS

    def __init__(self):
        self.calls = []

    def call(self, name, arguments=None, timeout=60.0):
        self.calls.append((name, dict(arguments or {})))
        return {}


def test_move_cursor_only_ever_moves_the_overlay_not_the_real_pointer():
    driver = DummyDriver()
    cursor = AgentCursor(driver, "jevdive")
    assert cursor.move(300, 200)
    assert driver.calls == [("move_cursor", {"session": "jevdive", "x": 300, "y": 200, "scope": "window"})]
    assert "desktop" not in str(driver.calls)  # desktop scope would move the user's real mouse


def test_show_is_once_and_hide_is_quiet():
    driver = DummyDriver()
    cursor = AgentCursor(driver, "jevdive")
    assert cursor.show() and cursor.show()
    assert [name for name, _ in driver.calls] == ["start_session", "set_agent_cursor_enabled"]
    cursor.hide()
    cursor.hide()
    assert [name for name, _ in driver.calls].count("set_agent_cursor_enabled") == 2


def test_only_pointer_tools_prepare_the_cursor():
    assert {"click", "double_click", "right_click", "drag"} <= POINTER_TOOLS
    assert "press_key" not in POINTER_TOOLS and "type_text" not in POINTER_TOOLS
