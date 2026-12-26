"""DecisionRunner: the engine's closed-candidate loop over cua-driver.

One step: observe the window through cua-driver (UIA tree + snapshot id), build
a closed candidate table, ask a decision provider to pick one ID, validate the
answer, gate risky candidates behind the Allow prompt, dispatch at most one
driver action, then re-observe and verify the window changed.

The model never sees tool names, coordinates or screenshot bytes, and its
answer is only an ID resolved against the immutable table built before the ask.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Literal, Mapping

from .models import DecisionModel, DecisionRequest, DecisionResult, choose
from .native import NativeControl, NativeObservation, element_state, eligible_controls
from .native_roles import Platform
from .request import REQUEST_SCHEMA_V2, validate_request

MAX_CANDIDATES = 24
HISTORY_LIMIT = 8
ACTION_VERB: Mapping[str, str] = {
    "press": "Press",
    "toggle": "Toggle",
    "select": "Select",
    "open_menu": "Open menu",
    "set_text": "Type into",
}
Outcome = Literal["verified", "abstained", "denied", "stopped", "error", "max_steps"]


@dataclass(frozen=True)
class Candidate:
    """One row of the closed table: what the model may pick and what it does."""

    id: str
    description: str
    tool: str | None = None
    arguments: Mapping[str, Any] = field(default_factory=dict)
    risk: frozenset[str] = frozenset()
    control: NativeControl | None = None


@dataclass
class RunResult:
    outcome: Outcome
    steps: int
    detail: str
    model: str = ""
    history: list[dict[str, str]] = field(default_factory=list)

    def to_wire(self) -> dict[str, Any]:
        return {"outcome": self.outcome, "steps": self.steps, "detail": self.detail, "model": self.model, "history": list(self.history)}


Postcondition = Callable[[NativeObservation, NativeObservation, Candidate], "tuple[bool, str]"]


def window_changed(before: NativeObservation, after: NativeObservation, _candidate: Candidate) -> tuple[bool, str]:
    """The default postcondition: the fresh tree differs from the one before the action."""
    added, removed = _diff(before, after)
    if added or removed:
        return True, _describe_diff(added, removed)
    return False, "nothing on screen changed"


def _labels(observation: NativeObservation) -> list[tuple[str, str]]:
    out = []
    for element in observation.elements:
        role = element.get("role")
        label = element.get("label")
        if isinstance(role, str) and isinstance(label, str) and label.strip():
            out.append((role.lower(), label.strip()))
    return out


def _diff(before: NativeObservation, after: NativeObservation) -> tuple[list[str], list[str]]:
    old = _labels(before)
    new = _labels(after)
    remaining = list(new)
    removed: list[str] = []
    for item in old:
        if item in remaining:
            remaining.remove(item)
        else:
            removed.append(item[1])
    added = [label for _, label in remaining]
    return added, removed


STOPWORDS = frozenset({
    "the", "a", "an", "in", "on", "of", "to", "and", "or", "for", "with", "at", "by", "from", "it",
    "this", "that", "then", "now", "me", "my", "please", "click", "press", "tap", "hit", "button",
    "buttons", "app", "window", "screen",
})


def _words(text: str) -> set[str]:
    """Lowercased words worth matching against a control label (no filler verbs)."""
    return {word for word in re.findall(r"[a-z0-9]+", text.lower()) if len(word) >= 2 and word not in STOPWORDS}


def _most_relevant(controls: tuple[NativeControl, ...], goal: str) -> list[NativeControl]:
    """Order controls by how many goal words their label shares, then by tree order.

    The table is capped (24 action candidates, like jev-use), so a goal that
    names a control ("press Seven") puts that control first instead of letting
    the cap drop it. This only chooses what is offered; it never authorises.
    """
    wanted = _words(goal)

    def score(control: NativeControl) -> tuple[int, int]:
        return (-len(wanted & _words(control.label)), control.element_index)

    return sorted(controls, key=score)


def _describe_diff(added: list[str], removed: list[str]) -> str:
    parts: list[str] = []
    if added:
        parts.append("now shows " + ", ".join(f"“{label}”" for label in added[:3]))
    if removed:
        parts.append("no longer shows " + ", ".join(f"“{label}”" for label in removed[:3]))
    return "; ".join(parts)


class DecisionRunner:
    def __init__(
        self,
        driver: Any,
        model: DecisionModel,
        *,
        platform: Platform = "windows",
        session: str = "jevdive",
        on_event: Callable[[dict], None] = lambda event: None,
        confirm: Callable[[str], bool] | None = None,
        should_stop: Callable[[], bool] = lambda: False,
        min_score: float = 0.55,
        min_margin: float = 0.15,
        max_steps: int = 12,
        history_limit: int = HISTORY_LIMIT,
        postcondition: Postcondition = window_changed,
        max_candidates: int = MAX_CANDIDATES,
        capture: Callable[[], bytes] | None = None,
        compose: Callable[[str, list[dict[str, str]]], str] | None = None,
        review: Callable[[str], str | None] | None = None,
        live: Callable[[], Mapping[str, Any] | None] | None = None,
    ) -> None:
        self.driver = driver
        self.model = model
        self.platform = platform
        self.session = session
        self.on_event = on_event
        self.confirm = confirm
        self.should_stop = should_stop
        self.min_score = min_score
        self.min_margin = min_margin
        self.max_steps = max_steps
        self.history_limit = history_limit
        self.postcondition = postcondition
        self.max_candidates = max_candidates
        # type-text: the LLM composes the literal text (compose(goal, history) -> text);
        # review(text) is the Allow gate that can edit it (None = denied). Without
        # compose there is no type-text candidate and the loop is unchanged.
        # capture(): the screen as JPEG bytes for this step, when the provider reads images
        # (Jev with images). None leaves every request exactly as it was.
        self.capture = capture
        self.compose = compose
        self.review = review
        # live(): the newest speech text as {"text", "partial", "seq"}, or None. A new
        # seq becomes the goal for the next step, so the loop can act on a partial
        # before the sentence ends; the final replaces the partial's history marker.
        self.live = live
        self._live_seq: Any = None

    # -- observation -------------------------------------------------------------

    def observe(self, pid: int, window_id: int) -> NativeObservation:
        payload = self.driver.call(
            "get_window_state",
            {"pid": pid, "window_id": window_id, "tree_format": "elements", "include_screenshot": False, "session": self.session},
        )
        return NativeObservation.from_window_state(payload, expected_pid=pid, expected_window_id=window_id)

    def candidates(self, observation: NativeObservation, window_id: int, goal: str = "") -> list[Candidate]:
        controls = eligible_controls(observation, self.platform).controls
        controls = _most_relevant(controls, goal)[: self.max_candidates]
        rows: list[Candidate] = []
        for control in controls:
            verb = ACTION_VERB.get(control.action, "Act on")
            rows.append(
                Candidate(
                    id=control.id,
                    description=f"{verb} {control.role_class} “{control.label}” ({element_state(control)})",
                    tool="click",
                    arguments={
                        "pid": observation.pid,
                        "window_id": window_id,
                        "element_token": control.element_token,
                        "delivery_mode": "background",
                    },
                    risk=control.risk,
                    control=control,
                )
            )
        if self.compose is not None:
            rows.append(
                Candidate(
                    "type-text",
                    "Write the text the goal asks for with the LLM and type it into the focused field.",
                )
            )
        rows.append(Candidate("reobserve", "Look again before acting; the current view may be stale."))
        rows.append(Candidate("abstain", "Stop without acting; nothing here matches the goal."))
        return rows

    def request_for(self, goal: str, observation: NativeObservation, candidates: list[Candidate], history: list[dict[str, str]]) -> dict[str, Any]:
        controls = [c.control for c in candidates if c.control is not None]
        elements = [
            {"role_class": control.role_class, "label": control.label[:200], "state": element_state(control)}
            for control in controls[:64]
        ]
        return {
            "schema": REQUEST_SCHEMA_V2,
            "goal": goal,
            "capture_id": observation.capture_id or observation.snapshot_id or "snapshot",
            "regions": [],
            "history": history[-self.history_limit :],
            "candidates": [
                {"id": c.id, "description": c.description, **({"source": "ax"} if c.control is not None else {})}
                for c in candidates
            ],
            "snapshot_id": observation.snapshot_id,
            "elements": elements,
            "progress": [],
        }

    # -- live speech: a partial steers the goal, a final replaces it -------------

    def _apply_live_goal(self, goal: str, step: int, history: list[dict[str, str]]) -> str:
        """Take the newest speech text, if any, as the goal and note it in the history."""
        if self.live is None:
            return goal
        update = self.live()
        if not isinstance(update, Mapping):
            return goal
        seq = update.get("seq")
        if seq == self._live_seq:
            return goal
        text = str(update.get("text") or "").strip()
        if not text:
            return goal
        self._live_seq = seq
        partial = bool(update.get("partial"))
        if text != goal:
            goal = text
            self.on_event({"type": "decision", "step": step, "phase": "goal", "goal": goal[:200], "partial": partial})
        self._note_transcript(history, partial)
        return goal

    @staticmethod
    def _note_transcript(history: list[dict[str, str]], partial: bool) -> None:
        """One transcript marker in the history: a final replaces its partial, once."""
        marker = "partial" if partial else "final"
        for index in range(len(history) - 1, -1, -1):
            entry = history[index]
            if entry.get("selected_id") != "transcript":
                continue
            if entry.get("outcome") == marker:
                return
            if partial:
                return  # a late partial never overwrites a final
            history[index] = {"selected_id": "transcript", "outcome": "final"}
            return
        history.append({"selected_id": "transcript", "outcome": marker})

    # -- type-text: the LLM writes the literal text, the runner types it ---------

    def _type_tool(self) -> str:
        """The driver tool that types text into the focused field."""
        tools = getattr(self.driver, "tools", None) or {}
        for name in ("type_text", "type", "write_text", "set_value"):
            if name in tools:
                return name
        return "type_text"

    def _type_text(
        self,
        goal: str,
        step: int,
        before: NativeObservation,
        pid: int,
        window_id: int,
        history: list[dict[str, str]],
        last_model: str,
    ) -> RunResult | None:
        """Compose the text with the LLM, gate it, type it, verify. None means keep going."""
        assert self.compose is not None
        try:
            text = (self.compose(goal, list(history)) or "").strip()
        except Exception as error:  # every LLM in the chain failed: the task carries on
            self.on_event({"type": "decision", "step": step, "phase": "compose_failed", "detail": str(error)[:200]})
            history.append({"selected_id": "type-text", "outcome": "failed"})
            return None
        if not text:
            history.append({"selected_id": "type-text", "outcome": "failed"})
            return None
        if self.review is not None:  # the Allow gate shows the text and lets the user edit it
            edited = self.review(text)
            if edited is None:
                self.on_event({"type": "decision", "step": step, "phase": "denied", "selected_id": "type-text"})
                return RunResult("denied", step, "The user did not allow the text", last_model, history)
            text = edited.strip() or text
        self.on_event({"type": "decision", "step": step, "phase": "acting", "selected_id": "type-text", "tool": self._type_tool(), "text": text[:200]})
        try:
            self.driver.call(
                self._type_tool(),
                {"pid": pid, "window_id": window_id, "text": text, "delivery_mode": "background"},
                timeout=60.0,
            )
        except Exception as error:
            self.on_event({"type": "decision", "step": step, "phase": "action_failed", "selected_id": "type-text", "detail": str(error)[:200]})
            history.append({"selected_id": "type-text", "outcome": "failed"})
            return None
        after = self.observe(pid, window_id)
        candidate = Candidate("type-text", "Typed the composed text", tool=self._type_tool())
        ok, detail = self.postcondition(before, after, candidate)
        self.on_event({"type": "decision", "step": step, "phase": "verified" if ok else "unverified", "selected_id": "type-text", "detail": detail})
        history.append({"selected_id": "type-text", "outcome": "verified" if ok else "no_change"})
        if ok:
            return RunResult("verified", step, detail, last_model, history)
        return None

    # -- the loop ----------------------------------------------------------------

    def run(self, goal: str, pid: int, window_id: int, history: list[dict[str, str]] | None = None) -> RunResult:
        history = list(history) if history else []  # a call seeds the history of the last utterance
        last_model = ""
        for step in range(1, self.max_steps + 1):
            if self.should_stop():
                return RunResult("stopped", step - 1, "Stopped by the user", last_model, history)
            goal = self._apply_live_goal(goal, step, history)
            started = time.monotonic()
            before = self.observe(pid, window_id)
            candidates = self.candidates(before, window_id, goal)
            wire = self.request_for(goal, before, candidates, history)
            validated = validate_request(wire)
            request = DecisionRequest.from_validated(validated)
            if self.capture is not None:
                try:
                    from dataclasses import replace

                    request = replace(request, screenshot=self.capture())
                except Exception as error:  # no screen to show: the request goes as text, as before
                    self.on_event({"type": "decision", "step": step, "phase": "capture_failed", "detail": str(error)[:200]})
            decision: DecisionResult = choose(self.model, request)
            last_model = decision.model
            asked = round((time.monotonic() - started) * 1000)
            self.on_event({
                "type": "decision",
                "step": step,
                "phase": "decided",
                "kind": decision.kind,
                "selected_id": decision.selected_id,
                "model": decision.model,
                "confidence": decision.confidence,
                "probabilities": dict(decision.probabilities),
                "reason": decision.reason,
                "candidates": len(candidates),
                "ms": asked,
            })

            if decision.kind == "error":
                why = f"{decision.reason} ({decision.detail})" if decision.detail else decision.reason
                return RunResult("error", step, f"The model did not answer: {why}", last_model, history)
            if decision.kind == "abstain":
                return RunResult("abstained", step, "The model abstained", last_model, history)

            selected = next((c for c in candidates if c.id == decision.selected_id), None)
            if selected is None or (selected.tool is None and selected.id != "type-text"):  # reobserve, or an ID outside the table
                history.append({"selected_id": decision.selected_id or "reobserve", "outcome": "reobserve"})
                continue

            top = decision.probabilities.get(selected.id, 0.0)
            runner_up = max((v for k, v in decision.probabilities.items() if k != selected.id), default=0.0)
            if top < self.min_score or top - runner_up < self.min_margin:
                self.on_event({"type": "decision", "step": step, "phase": "low_confidence", "selected_id": selected.id, "score": top, "margin": top - runner_up})
                history.append({"selected_id": selected.id, "outcome": "reobserve"})
                continue

            if selected.id == "type-text":
                outcome = self._type_text(goal, step, before, pid, window_id, history, last_model)
                if outcome is not None:
                    return outcome
                continue

            if selected.risk:
                allowed = bool(self.confirm(f"Allow JevDive to {selected.description[0].lower() + selected.description[1:]}?")) if self.confirm else False
                if not allowed:
                    self.on_event({"type": "decision", "step": step, "phase": "denied", "selected_id": selected.id, "risk": sorted(selected.risk)})
                    return RunResult("denied", step, "The user did not allow the action", last_model, history)

            self.on_event({"type": "decision", "step": step, "phase": "acting", "selected_id": selected.id, "tool": selected.tool})
            try:
                self.driver.call(selected.tool, dict(selected.arguments), timeout=30.0)
            except Exception as error:  # the driver refused or failed: the task carries on from a fresh look
                self.on_event({"type": "decision", "step": step, "phase": "action_failed", "selected_id": selected.id, "detail": str(error)})
                history.append({"selected_id": selected.id, "outcome": "failed"})
                continue

            after = self.observe(pid, window_id)
            ok, detail = self.postcondition(before, after, selected)
            self.on_event({"type": "decision", "step": step, "phase": "verified" if ok else "unverified", "selected_id": selected.id, "detail": detail})
            history.append({"selected_id": selected.id, "outcome": "verified" if ok else "no_change"})
            if ok:
                return RunResult("verified", step, detail, last_model, history)
        return RunResult("max_steps", self.max_steps, f"Nothing verified after {self.max_steps} steps", last_model, history)
