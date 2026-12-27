"""Text-entry candidate binding from the upstream jev-use native source.

Adapted from trycua/cua's MIT-licensed ``examples/jev-use/python/sources.py``
(``NativeAccessibilitySource.type_text``). JevDive supplies the approved composed
text only after the model has chosen a field and the user has allowed the write.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping

from .native import NativeControl, NativeObservation, eligible_controls
from .native_roles import Platform

_SNAPSHOT = re.compile(r"s[0-9a-f]{8}\Z")


def is_occluded(observation: NativeObservation) -> bool:
    """Whether the driver says the Chromium accessibility tree may be stale."""
    return (observation.degraded_reason or "").startswith("chromium_occluded_possibly_stale")


def reveal_target(observation: NativeObservation, tools: Mapping[str, Any]) -> dict[str, int] | None:
    """Arguments for an Allow-gated reveal followed by a new observation, never a write."""
    if "bring_to_front" in tools and is_occluded(observation):
        return {"pid": observation.pid, "window_id": observation.window_id}
    return None


@dataclass(frozen=True)
class TextEntry:
    """An offered text action whose field and tool are not model arguments."""

    observation: NativeObservation
    control: NativeControl
    tool: str

    @property
    def id(self) -> str:
        return f"type:{self.control.id}"

    def target_arguments(self) -> dict[str, Any]:
        """The scope that the runner freezes before either model sees the table."""
        return {
            "pid": self.observation.pid,
            "window_id": self.observation.window_id,
            "element_token": self.control.element_token,
            "delivery_mode": "background",
        }

    def arguments(self, approved_text: str) -> dict[str, Any]:
        args = self.target_arguments()
        if self.tool == "type_text":
            args.update(text=approved_text, literal=True)
        else:
            args["value"] = approved_text
        return args

    def verified(self, after: NativeObservation, approved_text: str, platform: Platform) -> bool:
        """Verify the selected field's value, not a different field or any label diff."""
        if ((after.pid, after.window_id) != (self.observation.pid, self.observation.window_id)
                or after.snapshot_id == self.observation.snapshot_id):
            return False
        matched = [entry.control for entry in text_entries(after, platform, {self.tool: {}})
                   if entry.control.label == self.control.label]
        if len(matched) != 1 or matched[0].id != self.control.id or not approved_text:
            return False
        def normalize(value: str) -> str:
            return value.replace("\r\n", "\n").replace("\r", "\n")
        text = normalize(approved_text)
        old = self.control.value
        new = matched[0].value
        return new is not None and normalize(new) == text and (old is None or normalize(old) != text)


def text_entries(
    observation: NativeObservation, platform: Platform, tools: Mapping[str, Any]
) -> tuple[TextEntry, ...]:
    """Offer only actionable text fields with an exact token from this observed window."""
    snapshot = observation.snapshot_id
    if not snapshot or not _SNAPSHOT.fullmatch(snapshot):
        return ()
    if observation.degraded_reason:
        return ()
    tool = next((name for name in ("type_text", "set_value") if name in tools), None)
    if tool is None:
        return ()
    items = {element.get("element_index"): element for element in observation.elements
             if type(element.get("element_index")) is int}
    return tuple(
        TextEntry(observation, control, tool)
        for control in eligible_controls(observation, platform).controls
        if control.role_class == "text_input"
        and control.element_token == f"{snapshot}:{control.element_index}"
        and items[control.element_index].get("is_password") is not True
        and items[control.element_index].get("read_only") is not True
    )
