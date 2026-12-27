"""The whole cua-driver surface, classified once.

The decision layer may only ever choose from this catalogue, and the catalogue
must cover every tool the installed driver reports. ``driver_tools.json`` is a
snapshot of ``tools/list`` taken from the pinned driver so parity can be tested
without starting the driver; ``parity()`` compares a live or snapshot tool list
against the catalogue and names anything missing or extra.

A tool the driver gains later is *not* silently usable: ``unknown()`` lists it
so a test (and the router) can fail closed until it has a row here.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

READ = "read"        # observes only; changes nothing
INPUT = "input"      # keys, clicks, typing, scrolling, dragging in an app
WINDOW = "window"    # launch, kill, foreground, frame
BROWSER = "browser"  # one exactly-bound browser tab
FILES = "files"      # clipboard or filesystem
ADMIN = "admin"      # driver config, sessions, cursor, recording, updates
BATCH = "batch"      # arbitrary scripts / step lists

SNAPSHOT = Path(__file__).with_name("driver_tools.json")


@dataclass(frozen=True)
class Capability:
    tool: str
    kind: str
    # what the utterance or the observation must supply for the call to be grounded
    needs: tuple[str, ...] = ()
    # the deterministic modelless table may run it without asking a model
    modelless: bool = False
    # a decision model (first pass, screenshot re-ask or LLM fallback) may pick it
    offerable: bool = True
    # why it is not offerable, or why it is not modelless
    reason: str = ""


def _c(tool: str, kind: str, needs: Iterable[str] = (), *, modelless: bool = False,
       offerable: bool = True, reason: str = "") -> Capability:
    return Capability(tool, kind, tuple(needs), modelless, offerable, reason)


CAPABILITIES: tuple[Capability, ...] = (
    # -- observing ---------------------------------------------------------------
    _c("get_window_state", READ, ("pid", "window_id")),
    _c("get_desktop_state", READ),
    _c("get_screen_size", READ, modelless=True),
    _c("get_cursor_position", READ, modelless=True),
    _c("list_windows", READ, modelless=True),
    _c("list_apps", READ, modelless=True),
    _c("zoom", READ, ("pid", "window_id", "region")),
    _c("parse_visual_regions", READ, ("capture_id",)),
    _c("verify_state", READ, ("pid", "window_id", "expect")),
    _c("get_guide", READ, ("topic",)),
    _c("check_permissions", READ),
    # -- input in an app ---------------------------------------------------------
    _c("click", INPUT, ("element_token",), reason="element token comes from the latest get_window_state"),
    _c("double_click", INPUT, ("element_token",)),
    _c("right_click", INPUT, ("element_token",)),
    _c("type_text", INPUT, ("text",), modelless=True, reason="typed text is composed and Allow-gated"),
    _c("set_value", INPUT, ("element_token", "value")),
    _c("press_key", INPUT, ("key",), modelless=True),
    _c("hotkey", INPUT, ("keys",), modelless=True),
    _c("scroll", INPUT, ("direction",), modelless=True),
    _c("drag", INPUT, ("from", "to")),
    _c("invoke_menu", INPUT, ("pid", "window_id", "path")),
    # -- windows -----------------------------------------------------------------
    _c("bring_to_front", WINDOW, ("pid",)),
    _c("launch_app", WINDOW, ("name",), modelless=True),
    _c("kill_app", WINDOW, ("pid",)),
    _c("set_window_frame", WINDOW, ("pid", "window_id", "frame")),
    _c("debug_window_info", ADMIN, ("pid",), offerable=False, reason="diagnostics only"),
    # -- clipboard and files -----------------------------------------------------
    _c("clipboard_read", FILES, modelless=True),
    _c("clipboard_write", FILES, ("text",)),
    _c("browser_set_input_files", FILES, ("ref", "files"), reason="absolute paths must be spoken by the user"),
    _c("browser_download", FILES, ("ref", "directory"), reason="the destination directory must be spoken by the user"),
    # -- one exactly-bound browser tab -------------------------------------------
    _c("browser_prepare", BROWSER),
    _c("get_browser_state", BROWSER),
    _c("browser_navigate", BROWSER, ("tab_id", "url")),
    _c("browser_click", BROWSER, ("tab_id", "ref")),
    _c("browser_pointer", BROWSER, ("tab_id", "action")),
    _c("browser_type", BROWSER, ("tab_id", "ref", "text")),
    _c("browser_select", BROWSER, ("tab_id", "ref", "value")),
    _c("browser_dialog", BROWSER, ("tab_id", "action")),
    _c("browser_motion_policy", BROWSER, ("tab_id", "mode")),
    _c("page", BROWSER, ("pid", "window_id", "action")),
    # -- driver administration: catalogued, never chosen by a model --------------
    _c("run_script", BATCH, ("script",), offerable=False, reason="a script would bypass the per-action guard"),
    _c("run_steps", BATCH, ("steps",), offerable=False, reason="a batch would bypass the per-action guard"),
    _c("get_config", ADMIN, offerable=False, reason="driver administration"),
    _c("set_config", ADMIN, offerable=False, reason="driver administration"),
    _c("start_session", ADMIN, offerable=False, reason="driver administration"),
    _c("end_session", ADMIN, offerable=False, reason="driver administration"),
    _c("get_session", ADMIN, offerable=False, reason="driver administration"),
    _c("list_sessions", ADMIN, offerable=False, reason="driver administration"),
    _c("get_agent_cursor_state", ADMIN, offerable=False, reason="driver administration"),
    _c("set_agent_cursor_enabled", ADMIN, offerable=False, reason="driver administration"),
    _c("set_agent_cursor_theme", ADMIN, offerable=False, reason="driver administration"),
    _c("set_agent_cursor_motion", ADMIN, offerable=False, reason="driver administration"),
    _c("set_agent_cursor_badge", ADMIN, offerable=False, reason="driver administration"),
    _c("move_cursor", ADMIN, offerable=False, reason="moves the driver's overlay cursor, not the user's"),
    _c("start_recording", ADMIN, offerable=False, reason="driver administration"),
    _c("stop_recording", ADMIN, offerable=False, reason="driver administration"),
    _c("get_recording_state", ADMIN, offerable=False, reason="driver administration"),
    _c("install_extension", ADMIN, offerable=False, reason="driver administration"),
    _c("check_for_update", ADMIN, offerable=False, reason="driver administration"),
    _c("health_report", ADMIN, offerable=False, reason="driver diagnostics"),
)

BY_TOOL: dict[str, Capability] = {getattr(c, "tool"): c for c in CAPABILITIES}


def snapshot() -> list[str]:
    """The tool names the pinned driver reports (recorded from tools/list)."""
    return sorted(json.loads(SNAPSHOT.read_text(encoding="utf-8")))


def parity(tools: Iterable[str]) -> dict[str, list[str]]:
    """What the driver has that the catalogue lacks, and what the catalogue has that it lacks."""
    live = set(tools)
    known = set(BY_TOOL)
    return {"missing": sorted(live - known), "extra": sorted(known - live)}


def unknown(tools: Iterable[str]) -> list[str]:
    """Driver tools with no catalogue row: unusable until classified."""
    return parity(tools)["missing"]


def offerable() -> tuple[str, ...]:
    return tuple(c.tool for c in CAPABILITIES if c.offerable)


def modelless() -> frozenset[str]:
    return frozenset(c.tool for c in CAPABILITIES if c.modelless)


def kind(tool: str) -> str:
    c = BY_TOOL.get(tool)
    return c.kind if c else "unknown"


def candidate_ids(tools: Iterable[str] | None = None) -> tuple[str, ...]:
    """Decision candidate ids, one per offerable tool: ``cua:<tool>``."""
    names = set(tools) if tools is not None else set(BY_TOOL)
    return tuple(f"cua:{c.tool}" for c in CAPABILITIES if c.offerable and c.tool in names)


def describe(tool: str) -> str:
    """One line for a decision request: what this action does and what must ground it."""
    c = BY_TOOL.get(tool)
    if not c:
        return f"{tool}: unknown driver tool"
    needs = f" (needs {', '.join(c.needs)})" if c.needs else ""
    return f"{c.tool}: {c.kind} driver action{needs}"
