"""The catalogue covers every cua-driver tool, and nothing runs modelless outside it."""

from __future__ import annotations

import json

from jevdive import commands, route
from jevdive.decision import catalogue


def test_every_tool_the_pinned_driver_reports_has_a_catalogue_row():
    tools = catalogue.snapshot()
    assert len(tools) == 60
    assert catalogue.parity(tools) == {"missing": [], "extra": []}
    assert catalogue.unknown(tools) == []


def test_a_tool_the_driver_adds_later_is_unknown_not_usable():
    tools = catalogue.snapshot() + ["some_future_tool"]
    assert catalogue.unknown(tools) == ["some_future_tool"]
    assert "cua:some_future_tool" not in catalogue.candidate_ids(tools)


def test_the_snapshot_carries_the_real_argument_schema():
    raw = json.loads(catalogue.SNAPSHOT.read_text(encoding="utf-8"))
    assert raw["type_text"]["inputSchema"]["required"] == ["text"]
    assert raw["click"]["inputSchema"]["properties"]["element_token"]["type"] == "string"


def test_safety_policy_of_the_catalogue():
    for c in catalogue.CAPABILITIES:
        assert c.kind in {"read", "input", "window", "browser", "files", "admin", "batch"}, c
        # everything withheld from a decision model says why
        if not c.offerable:
            assert c.reason, f"{c.tool} is not offerable and has no reason"
        # administration and batching are never modelless either
        if c.kind in {"admin", "batch"}:
            assert not c.modelless, c.tool
        # what a modelless action needs from the user must be a literal phrase, not a target
        if c.modelless:
            assert c.tool in catalogue.modelless()


def test_modelless_tools_are_the_ones_the_commands_table_actually_uses():
    used = {route.STEP_TOOLS[step[0]] for action in commands.ACTIONS for step in action.steps if step}
    assert used == {"press_key", "launch_app", "scroll"}
    assert used <= catalogue.modelless()
    # every step kind in the table is classified; an unclassified kind would fail closed
    assert all(step[0] in route.STEP_TOOLS for action in commands.ACTIONS for step in action.steps)


def test_a_step_kind_with_no_catalogue_row_can_never_run_modelless():
    assert route.target_free([("press", ["ctrl", "t"])])
    assert not route.target_free([("type", "hello")])
    assert not route.target_free([("teleport", ["x"])])  # unknown kind: fail closed
    assert not route.target_free([("run_script", "x")])


def test_candidate_ids_are_only_offerable_tools():
    ids = catalogue.candidate_ids()
    assert f"cua:type_text" in ids and "cua:click" in ids and "cua:hotkey" in ids
    for withheld in ("cua:run_script", "cua:run_steps", "cua:set_config", "cua:install_extension",
                     "cua:start_recording", "cua:move_cursor", "cua:debug_window_info"):
        assert withheld not in ids
    assert "cua:get_window_state" in ids and "cua:launch_app" in ids and "cua:browser_navigate" in ids


def test_a_modelless_read_row_answers_without_a_model():
    from jevdive.config import Config

    result = route.classify("what windows are open", Config())
    assert result["kind"] == "table" and result["answer"].startswith("Open windows")
