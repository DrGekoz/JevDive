"""DecisionRunner: the engine's closed-candidate loop over cua-driver.

One step: observe the window through cua-driver (UIA tree + snapshot id), build
a closed candidate table, ask a decision provider to pick one ID, validate the
answer, gate risky candidates behind the Allow prompt, dispatch at most one
driver action, then re-observe and verify the window changed.

Neither the decision model nor the optional LLM escalation supplies executable
arguments. Both answer with an ID from the same caller-built table.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field, replace
from functools import lru_cache
from types import MappingProxyType
from typing import Any, Callable, Literal, Mapping

from . import catalogue
from .agent_cursor import AgentCursor
from .catalogue_args import ArgumentParser, BrowserTab, wire
from .guard import ActionGuard, GuardRejected
from .models import DecisionModel, DecisionRequest, DecisionResult, choose
from .native import NativeControl, NativeObservation, element_state, eligible_controls
from .native_roles import Platform, role_class
from .request import REQUEST_SCHEMA_V2, RESERVED_IDS, validate_request
from .text_entry import TextEntry, is_occluded, reveal_target, text_entries

log = logging.getLogger(__name__)

MAX_CANDIDATES = 24
HISTORY_LIMIT = 8
# The decision table can synthesise its own rows, so an empty accessibility tree is
# not a dead end (Opera GX exposes no controls at all). IDs are fixed prefixes the
# model cannot invent: the guard checks the selected ID against these exact rows.
LOOK_AT_SCREEN_ID = "look-at-screen"
REVEAL_WINDOW_ID = "reveal-window"
LEGACY_TYPE_ID = "type-text"
KEY_PREFIX = "key:"
APP_PREFIX = "app:"
MAX_KEY_CANDIDATES = 6
MAX_APP_CANDIDATES = 2
MAX_WIDE_KEYS = 18  # every key sequence the commands table carries in the full action list
MAX_WIDE_CONTROLS = 10  # observed controls offered beside the full action list
ACTION_VERB: Mapping[str, str] = {
    "press": "Press",
    "toggle": "Toggle",
    "select": "Select",
    "open_menu": "Open menu",
}
Outcome = Literal["verified", "abstained", "denied", "stopped", "error", "max_steps", "need_screen"]


@dataclass(frozen=True)
class Candidate:
    """One row of the closed table: what the model may pick and what it does."""

    id: str
    description: str
    tool: str | None = None
    arguments: Mapping[str, Any] = field(default_factory=dict)
    risk: frozenset[str] = frozenset()
    control: NativeControl | None = None
    text_entry: TextEntry | None = field(default=None, repr=False)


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
    """The default postcondition: the fresh tree differs from the one before the action.

    Label diff first (the controls changed); the raw tree markdown is a second signal
    for a window whose accessibility walk reports no labelled elements at all, which is
    what a Chromium window like Opera GX looks like.
    """
    added, removed = _diff(before, after)
    if added or removed:
        return True, _describe_diff(added, removed)
    if before.tree_markdown and after.tree_markdown and before.tree_markdown != after.tree_markdown:
        return True, "the window's accessibility tree changed"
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


# A phrase's own regex scaffolding must never match a goal word: {OBJECT} expands to
# filler phrases, and "open"/"make" head nearly every entry in the table.
_PHRASE_IGNORE = frozenset({"object", "open", "make", "give", "show", "run", "use"})


def _phrase_words(phrase: str) -> frozenset[str]:
    """The literal words a sentence regex carries (its scaffolding and filler dropped)."""
    return frozenset(
        word
        for word in re.findall(r"[a-z0-9]+", phrase.lower())
        if len(word) >= 2 and word not in STOPWORDS and word not in _PHRASE_IGNORE
    )


@lru_cache(maxsize=1)
def key_actions() -> tuple[tuple[str, str, tuple[tuple[str, ...], ...], frozenset[str], frozenset[str]], ...]:
    """The commands table's pure key-sequence actions, ready for the decision table.

    One row is (action id, its done text, the key steps, the id's words, the phrase's
    words). Scroll distances, typing and app launches are left out: only a plain
    ``("press", [keys])`` sequence can be offered without inventing arguments.
    """
    from jevdive import commands

    rows = []
    for action in commands.ACTIONS:
        if not action.steps or any(step[0] != "press" for step in action.steps):
            continue
        keys = tuple(tuple(step[1]) for step in action.steps)
        rows.append((action.id, action.done, keys, _words(action.id.replace(".", " ")), _phrase_words(action.phrase)))
    return tuple(rows)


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
        escalate: Callable[[str, NativeObservation, list[Candidate], list[dict], bytes | None], str | None] | None = None,
        trace: Callable[[dict], None] | None = None,
        press: Callable[[list[str]], None] | None = None,
        start: Callable[[str | list[str]], None] | None = None,
        apps: Callable[[str], str | None] | None = None,
        screen: Callable[[], bytes] | None = None,
        screen_retry: bool = True,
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
        self.escalate = escalate
        self.trace = trace
        # press(keys) / start(target) run one commands-table step through the app's own
        # executor, so key and app candidates reuse the existing step semantics. Each is
        # opt-in: without it those rows are simply not offered.
        self.press = press
        self.start = start
        # apps(name) -> the program or shortcut to start (jevdive.apps.find), or None.
        self.apps = apps
        # screen(): the window as image bytes on demand. It is captured only when the model
        # asks to look, or once when a text-only answer abstains (screen_retry). capture()
        # stays the per-step image for providers that read one every step.
        self.screen = screen
        self.screen_retry = screen_retry
        # Each phrase is resolved once per runner: the table is rebuilt every step, and a
        # Start-menu walk per phrase per step would be paid again and again.
        self._app_cache: dict[str, str | None] = {}
        # The visible second pointer: cua-driver's session cursor. Pointer decisions carry the
        # session label, so the driver glides the cursor to the control the model picked.
        self.agent_cursor = AgentCursor(driver, session)

    def capture_screen(self) -> bytes | None:
        """The image for a look-at-screen re-ask, or None when there is nothing to capture."""
        for source in (self.screen, self.capture):
            if source is None:
                continue
            try:
                shot = source()
            except Exception as error:
                self._emit({"type": "decision", "phase": "capture_failed", "detail": str(error)[:200]})
                continue
            if shot:
                return shot
        return None

    def _emit(self, event: dict) -> None:
        if self.trace is not None:
            try:
                self.trace(dict(event))
            except Exception:
                log.debug("decision trace failed", exc_info=True)
        self.on_event(event)

    def _emit_decided(self, step: int, decision: DecisionResult, candidates: list[Candidate], started: float, *, retry: bool = False) -> None:
        """The one 'decided' event per model answer (``retry`` marks the screenshot re-ask's)."""
        event = {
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
            "ms": round((time.monotonic() - started) * 1000),
        }
        if retry:
            event["retry"] = True
        self._emit(event)

    @staticmethod
    def _scores(decision: DecisionResult, selected_id: str) -> tuple[float, float]:
        """The selected id's score and its margin over the runner-up."""
        top = decision.probabilities.get(selected_id, 0.0)
        runner_up = max((value for key, value in decision.probabilities.items() if key != selected_id), default=0.0)
        return top, top - runner_up

    def _low(self, decision: DecisionResult) -> bool:
        """Whether a picked candidate is under the score or margin floor."""
        if decision.kind != "selected":
            return False
        top, margin = self._scores(decision, decision.selected_id or "")
        return top < self.min_score or margin < self.min_margin

    # -- observation -------------------------------------------------------------

    def _call(self, tool: str, args: Mapping[str, Any], timeout: float = 30.0) -> Any:
        """Dispatch one driver call, with the session cursor shown for pointer actions."""
        self.agent_cursor.prepare(tool)
        return self.driver.call(tool, self.agent_cursor.args_for(tool, args), timeout=timeout)

    def observe(self, pid: int, window_id: int) -> NativeObservation:
        payload = self.driver.call(
            "get_window_state",
            {"pid": pid, "window_id": window_id, "tree_format": "elements", "include_screenshot": False, "session": self.session},
        )
        return NativeObservation.from_window_state(payload, expected_pid=pid, expected_window_id=window_id)

    def _key_candidates(self, goal: str, wide: bool = False) -> list[Candidate]:
        """Key sequences the goal's own words name, as ``key:<action id>`` rows.

        Scored on the id's words (heavily) and the normalised phrase's words, so
        "new tab" offers ``key:tab-new`` (ctrl+t) and "close tab" offers
        ``key:tab-close`` (ctrl+w) without the accessibility tree saying anything.
        """
        if self.press is None:
            return []
        wanted = _words(goal)
        if not wanted and not wide:
            return []
        scored: list[tuple[int, str, str, tuple[tuple[str, ...], ...]]] = []
        for action_id, done, keys, id_words, phrase_words in key_actions():
            shared = wanted & (id_words | phrase_words)
            score = 2 * len(wanted & id_words) + len(wanted & phrase_words)
            # The shortlist needs a shared word and a real score; the full action list
            # carries every key sequence, the goal's own words only ordering them.
            if wide:
                if shared:
                    score += 1
            elif not shared or score < 2:  # one phrase word alone is too weak to offer a keystroke
                continue
            scored.append((score, action_id, done, keys))
        scored.sort(key=lambda row: (-row[0], row[1]))
        rows: list[Candidate] = []
        for _score, action_id, done, keys in scored[:MAX_KEY_CANDIDATES if not wide else MAX_WIDE_KEYS]:
            label = " then ".join("+".join(step) for step in keys)
            rows.append(
                Candidate(
                    f"{KEY_PREFIX}{action_id.replace('.', '-')}",
                    f"Press {label}: {done.rstrip('.')}.",
                    arguments={"action": action_id, "steps": [list(step) for step in keys]},
                )
            )
        return rows

    def _app_candidates(self, goal: str) -> list[Candidate]:
        """Installed apps the goal names, as ``app:<name>`` rows that start them."""
        if self.apps is None:
            return []
        words = [word for word in re.findall(r"[a-z0-9+.-]+", goal.lower()) if len(word) >= 2 and word not in STOPWORDS]
        tried: set[str] = set()
        rows: list[Candidate] = []
        for size in (3, 2, 1):  # "opera gx" before "opera", so the id names what was said
            for index in range(len(words) - size + 1):
                phrase = " ".join(words[index : index + size])
                if phrase in tried:
                    continue
                tried.add(phrase)
                if phrase in self._app_cache:
                    target = self._app_cache[phrase]
                else:
                    try:
                        target = self.apps(phrase)
                    except Exception:  # a lookup that fails must never stop the table
                        log.debug("app lookup failed for %r", phrase, exc_info=True)
                        target = None
                    self._app_cache[phrase] = target if isinstance(target, str) else None
                if not isinstance(target, str) or not target.strip():
                    continue
                app_id = APP_PREFIX + re.sub(r"[^a-z0-9._:-]", "-", phrase)
                if any(row.id == app_id for row in rows):
                    continue
                rows.append(Candidate(app_id, f"Start {phrase}: {target.strip()}", arguments={"app": phrase, "target": target.strip()}))
                if len(rows) >= MAX_APP_CANDIDATES:
                    return rows
        return rows

    def candidates(self, observation: NativeObservation, window_id: int, goal: str = "", *,
                   browser: BrowserTab | None = None, wide: bool = False) -> list[Candidate]:
        """The action table for one decision; ``wide`` is the full action list.

        The default table is the shortlist: what the goal's own words and the accessibility
        tree make relevant, inside one ``max_candidates`` ceiling. ``wide`` drops the shortlist
        filter - every offerable cua-driver tool the argument parser can bind, every key
        sequence the commands table carries, every app the goal names, and the observed
        controls. Both tables are equally closed: the model still returns only an id from the
        rows the runner built, and ActionGuard approves nothing that was not offered, so
        widening the menu never lets a model invent an action, target or argument.
        """
        tools = getattr(self.driver, "tools", None) or {}
        synthetic = []
        target = reveal_target(observation, tools)
        if target is not None:
            synthetic.append(Candidate(
                REVEAL_WINDOW_ID, "Bring the covered window to the front and look again before acting.",
                tool="bring_to_front", arguments=MappingProxyType(target), risk=frozenset({"foreground"}),
            ))
        synthetic.extend(self._key_candidates(goal, wide=wide) + self._app_candidates(goal))
        synthetic.append(Candidate(LOOK_AT_SCREEN_ID, "Look at the screen: capture it as an image and look again before choosing."))

        entries = ({entry.control.id: entry for entry in text_entries(observation, self.platform, tools)}
                   if self.compose is not None else {})
        if (self.compose is not None and not entries and observation.complete and not observation.truncated
                and not observation.degraded_reason and not any(
                    role_class(element.get("role"), self.platform) == "text_input" for element in observation.elements
                )):
            synthetic.append(Candidate(
                LEGACY_TYPE_ID,
                "Write the text the goal asks for with the LLM and type it into the already focused field.",
            ))

        controls = () if is_occluded(observation) else eligible_controls(observation, self.platform).controls
        parser = ArgumentParser(observation, self.platform, goal, browser, self.session, target is not None)

        def control_rows(limit: int) -> list[Candidate]:
            built: list[Candidate] = []
            for control in _most_relevant(controls, goal):
                if len(built) >= limit:
                    break
                state = element_state(control)
                if (entry := entries.get(control.id)) is not None:
                    built.append(Candidate(
                        entry.id, f"Write and enter the requested text in “{control.label}” ({state}).",
                        tool=entry.tool, arguments=MappingProxyType(entry.target_arguments()), text_entry=entry,
                    ))
                    if len(built) >= limit:
                        break
                if control.role_class == "text_input":
                    if not observation.snapshot_id or control.element_token != f"{observation.snapshot_id}:{control.element_index}":
                        continue
                    description = f"Put the cursor in “{control.label}” ({state}); focus only, without typing."
                else:
                    verb = ACTION_VERB.get(control.action, "Act on")
                    description = f"{verb} {control.role_class} “{control.label}” ({state})"
                built.append(
                    Candidate(
                        id=control.id,
                        description=description,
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
            return built

        if wide:
            # The full action list: no shortlist ceiling (request.MAX_CANDIDATES is the outer
            # bound). The controls that are on screen lead, then every action CUA can perform.
            rows = control_rows(MAX_WIDE_CONTROLS)
            rows.extend(synthetic)
            rows.extend(Candidate(row.id, row.description, row.tool, row.arguments, row.risk, row.control)
                        for row in parser.full_band(tools))
            rows.append(Candidate("reobserve", "Look again before acting; the current view may be stale."))
            rows.append(Candidate("abstain", "Stop without acting; nothing here matches the goal."))
            return rows

        # Every action, including typing and recovery, shares one ceiling. Only
        # reobserve and abstain sit outside it. Covered AX trees may be stale.
        synthetic = synthetic[:max(0, self.max_candidates)]
        budget = max(0, self.max_candidates - len(synthetic))
        # Keep room for a field write and its focus action ahead of fallback reads.
        keep_ax = min(budget, 2 if entries else bool(controls))
        band = parser.band(tools)[:budget - keep_ax]
        rows = control_rows(budget - len(band))
        rows.extend(synthetic)
        rows.extend(Candidate(row.id, row.description, row.tool, row.arguments, row.risk, row.control) for row in band)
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
            self._emit({"type": "decision", "step": step, "phase": "goal", "goal": goal[:200], "partial": partial})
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

    def _legacy_type_tool(self) -> str | None:
        """Compatibility path for a normal tree which has no text inputs."""
        tools = getattr(self.driver, "tools", None) or {}
        return next((name for name in ("type_text", "type", "write_text") if name in tools), None)

    def _type_text(
        self,
        goal: str,
        step: int,
        before: NativeObservation,
        selected: Candidate,
        history: list[dict[str, str]],
        last_model: str,
    ) -> RunResult | None:
        """Compose, review and dispatch the guard-approved row, then read the field back."""
        assert self.compose is not None
        selected_id = selected.id
        entry = selected.text_entry
        try:
            text = (self.compose(goal, list(history)) or "").strip()
        except Exception as error:  # every LLM in the chain failed: the task carries on
            self._emit({"type": "decision", "step": step, "phase": "compose_failed", "detail": str(error)[:200]})
            history.append({"selected_id": selected_id, "outcome": "failed"})
            return None
        if not text:
            history.append({"selected_id": selected_id, "outcome": "failed"})
            return None
        if self.should_stop():
            return RunResult("stopped", step, "Stopped by the user", last_model, history)
        approved_text = self.review(text) if self.review is not None else None
        if not approved_text or not approved_text.strip():
            self._emit({"type": "decision", "step": step, "phase": "denied", "selected_id": selected_id})
            return RunResult("denied", step, "The user did not allow the text", last_model, history)
        if self.should_stop():
            return RunResult("stopped", step, "Stopped by the user", last_model, history)
        tool = entry.tool if entry is not None else self._legacy_type_tool()
        try:
            if tool is None:
                raise GuardRejected("driver advertises no focused typing tool")
            args = (entry.arguments(approved_text) if entry is not None else {
                "pid": before.pid, "window_id": before.window_id, "text": approved_text, "delivery_mode": "background",
            })
            self._emit({"type": "decision", "step": step, "phase": "acting", "selected_id": selected_id, "tool": tool})
            self._call(tool, args, timeout=60.0)
            after = self.observe(before.pid, before.window_id)
            if entry is None:
                ok, detail = self.postcondition(before, after, selected)
            else:
                ok = entry.verified(after, approved_text, self.platform)
                detail = "The selected field contains the approved text" if ok else "Could not verify the text in the selected field"
        except Exception as error:
            self._emit({"type": "decision", "step": step, "phase": "action_failed", "selected_id": selected_id, "detail": str(error)[:200]})
            history.append({"selected_id": selected_id, "outcome": "failed"})
            return None
        self._emit({"type": "decision", "step": step, "phase": "verified" if ok else "unverified", "selected_id": selected_id, "detail": detail})
        history.append({"selected_id": selected_id, "outcome": "verified" if ok else "no_change"})
        if ok:
            return RunResult("verified", step, detail, last_model, history)
        return None

    # -- catalogue actions: frozen tool arguments, guarded once -----------------

    def _catalogue_step(self, selected: Candidate, step: int, before: NativeObservation,
                        browser: BrowserTab | None, history: list[dict[str, str]], model: str
                        ) -> tuple[RunResult | None, BrowserTab | None]:
        tool = selected.tool
        capability = catalogue.BY_TOOL.get(tool)
        args = wire(selected.arguments)
        detail = "Could not verify the requested effect"
        outcome = "no_change"
        next_tab = None
        try:
            if not capability or not capability.offerable or selected.id != f"cua:{tool}":
                raise GuardRejected("tool was not authorized by the catalogue")
            self._emit({"type": "decision", "step": step, "phase": "acting", "selected_id": selected.id, "tool": tool})
            data = self._call(tool, args, timeout=30.0)
            after = self.observe(before.pid, before.window_id)
            if tool == "get_browser_state":
                next_tab = BrowserTab.observed(data)
                outcome = "observed" if next_tab is not None else "no_change"
                detail = "Observed a bound browser tab" if next_tab else "Could not bind a tab in the observed window"
            elif tool == "browser_navigate" and browser is not None:
                scope = {key: args[key] for key in ("target_id", "tab_id", "session") if key in args}
                next_tab = BrowserTab.observed(self.driver.call("get_browser_state", scope, timeout=30.0), browser.tab_id)
                normalize = lambda value: (value or "").rstrip("/")
                if (next_tab is not None and next_tab.target_id == browser.target_id and browser.url
                        and normalize(next_tab.url) == normalize(args["url"]) != normalize(browser.url)):
                    outcome, detail = "verified", f"The observed browser tab navigated to {args['url']}"
            elif tool == "clipboard_write" and "clipboard_read" in (getattr(self.driver, "tools", None) or {}):
                readback = self.driver.call("clipboard_read", {"include_text": True, **({"session": self.session} if self.session else {})})
                if readback.get("text") == args["text"]:
                    outcome, detail = "verified", "The clipboard contains the requested text"
            elif tool in {"set_value", "type_text"} and selected.control is not None:
                if TextEntry(before, selected.control, tool).verified(after, args.get("value", args.get("text")), self.platform):
                    outcome, detail = "verified", "The selected field contains the requested text"
            elif selected.control is not None and selected.control.role_class == "text_input":
                outcome, detail = "focus_attempted", "Interacted with the field; no text entry verified"
            elif tool == "verify_state":
                if data.get("status") == "satisfied" or data.get("verdict") == "satisfied":
                    outcome, detail = "verified", "The requested predicate was satisfied"
            elif tool in {"browser_prepare", "bring_to_front"}:
                outcome, detail = "observed", "Window/browser preparation attempted; inspect again"
            elif capability.kind == catalogue.READ or tool in {"page", "clipboard_read"}:
                outcome, detail = "observed", "The driver returned an observation"
                if isinstance(data.get("text"), str) and (tool == "page" or args.get("include_text")):
                    outcome, detail = "verified", data["text"][:4000]
                elif tool == "get_screen_size" and type(data.get("width")) is int and type(data.get("height")) is int:
                    outcome, detail = "verified", f"Screen size: {data['width']} × {data['height']}"
            else:
                ok, detail = self.postcondition(before, after, selected)
                if not ok and before.title and after.title and before.title != after.title:
                    ok, detail = True, "The observed window title changed"
                if not ok and tool == "set_window_frame" and before.window_bounds != after.window_bounds:
                    ok, detail = after.window_bounds == (args["x"], args["y"], args["width"], args["height"]), "The window bounds matched the request"
                outcome = "verified" if ok else "no_change"
        except Exception as error:
            outcome, detail = "failed", str(error)[:200]
        # Observation-only evidence never completes an input goal. No raw driver
        # payload, IDs or clipboard text are added to the model's history.
        history.append({"selected_id": selected.id, "outcome": outcome})
        self._emit({"type": "decision", "step": step, "phase": outcome, "selected_id": selected.id})
        return (RunResult("verified", step, detail, model, history) if outcome == "verified" else None), next_tab

    # -- key and app steps: the caller's executor, the same verification ----------

    def _step_for(self, candidate: Candidate) -> tuple[str, Any] | None:
        """The (kind, payload) a synthesised key/app row runs, or None without an executor."""
        if candidate.id.startswith(KEY_PREFIX) and self.press is not None:
            steps = candidate.arguments.get("steps")
            if isinstance(steps, (list, tuple)) and steps and all(isinstance(step, (list, tuple)) and step for step in steps):
                return "press", [list(step) for step in steps]
            return None
        if candidate.id.startswith(APP_PREFIX) and self.start is not None:
            target = candidate.arguments.get("target")
            return ("start", target) if isinstance(target, str) and target.strip() else None
        return None

    def _run_step(
        self,
        kind: str,
        payload: Any,
        selected: Candidate,
        step: int,
        before: NativeObservation,
        pid: int,
        window_id: int,
        history: list[dict[str, str]],
        last_model: str,
    ) -> RunResult | None:
        """Run one key sequence or app launch through the executor, then verify. None means keep going."""
        self._emit({"type": "decision", "step": step, "phase": "acting", "selected_id": selected.id, "tool": kind})
        try:
            if kind == "press":
                for keys in payload:
                    self.press(list(keys))
            else:
                self.start(payload)
        except Exception as error:  # the executor refused or failed: the task carries on from a fresh look
            self._emit({"type": "decision", "step": step, "phase": "action_failed", "selected_id": selected.id, "detail": str(error)[:200]})
            history.append({"selected_id": selected.id, "outcome": "failed"})
            return None
        after = self.observe(pid, window_id)
        ok, detail = self.postcondition(before, after, selected)
        self._emit({"type": "decision", "step": step, "phase": "verified" if ok else "unverified", "selected_id": selected.id, "detail": detail})
        history.append({"selected_id": selected.id, "outcome": "verified" if ok else "no_change"})
        if ok:
            return RunResult("verified", step, detail, last_model, history)
        return None

    # -- the loop ----------------------------------------------------------------

    def run(
        self,
        goal: str,
        pid: int,
        window_id: int,
        history: list[dict[str, str]] | None = None,
        *,
        with_screen: bool = False,
    ) -> RunResult:
        """One closed-candidate run; the session's agent cursor is hidden when it ends."""
        try:
            return self._run(goal, pid, window_id, history, with_screen=with_screen)
        finally:
            self.agent_cursor.hide()

    def _run(
        self,
        goal: str,
        pid: int,
        window_id: int,
        history: list[dict[str, str]] | None = None,
        *,
        with_screen: bool = False,
    ) -> RunResult:
        """One closed-candidate run. ``with_screen`` asks with the image on every step.

        A ``need_screen`` result means the model asked to look at the screen: the caller
        re-asks the same goal and history with ``with_screen=True``.
        """
        history = list(history) if history else []  # a call seeds the history of the last utterance
        last_model = ""
        guard = ActionGuard()
        invalidated_snapshots: set[str] = set()
        pending_reveal: tuple[dict[str, str], str | None] | None = None
        browser: BrowserTab | None = None
        wide_done = False  # the full action list is offered once, on the first unsettled answer
        for step in range(1, self.max_steps + 1):
            if self.should_stop():
                return RunResult("stopped", step - 1, "Stopped by the user", last_model, history)
            goal = self._apply_live_goal(goal, step, history)
            started = time.monotonic()
            before = self.observe(pid, window_id)
            if pending_reveal is not None:
                recovery, previous_snapshot = pending_reveal
                recovered = bool(before.snapshot_id and before.snapshot_id != previous_snapshot and not before.degraded_reason)
                recovery["outcome"] = "recovered" if recovered else "no_change"
                self._emit({"type": "decision", "step": step, "phase": recovery["outcome"], "selected_id": REVEAL_WINDOW_ID})
                pending_reveal = None
            if before.snapshot_id in invalidated_snapshots:
                continue  # never build a new action table from a pre-reveal token
            # Both models pick from this table; only the runner owns executable rows.
            candidates = [
                replace(candidate, arguments=MappingProxyType(dict(candidate.arguments)))
                for candidate in (self.candidates(before, window_id, goal, browser=browser) if browser is not None
                                  else self.candidates(before, window_id, goal))
            ]
            wire = self.request_for(goal, before, candidates, history)
            validated = validate_request(wire)
            request = DecisionRequest.from_validated(validated)
            if self.capture is not None:
                try:
                    request = replace(request, screenshot=self.capture())
                except Exception as error:  # no screen to show: the request goes as text, as before
                    self._emit({"type": "decision", "step": step, "phase": "capture_failed", "detail": str(error)[:200]})
            elif with_screen:  # the model asked to look, so this decision carries the image
                shot = self.capture_screen()
                if shot is not None:
                    request = replace(request, screenshot=shot)
            decision: DecisionResult = choose(self.model, request)
            last_model = decision.model
            self._emit_decided(step, decision, candidates, started)

            if decision.kind == "reobserve":
                history.append({"selected_id": "reobserve", "outcome": "reobserve"})
                continue

            selected_id, low_confidence = decision.selected_id or "", self._low(decision)
            if low_confidence:
                top, margin = self._scores(decision, selected_id)
                self._emit({"type": "decision", "step": step, "phase": "low_confidence", "selected_id": selected_id, "score": top, "margin": margin})

            # -- the full action list -----------------------------------------------------
            # A pick that did not settle on the shortlist is re-asked against EVERY action CUA
            # can perform: the fuzzy shortlist is a convenience, never the limit of what the
            # model may choose. One closed table again - the same ActionGuard approves the pick,
            # so a wider menu never widens what the model can make up.
            if not wide_done and (decision.kind in {"abstain", "error"} or low_confidence) and (getattr(self.driver, "tools", None) or {}):
                wide_done = True
                wide = (self.candidates(before, window_id, goal, browser=browser, wide=True) if browser is not None
                        else self.candidates(before, window_id, goal, wide=True))
                if len(wide) > len(candidates):
                    candidates = [replace(candidate, arguments=MappingProxyType(dict(candidate.arguments)))
                                  for candidate in wide]
                    wire = self.request_for(goal, before, candidates, history)
                    request = DecisionRequest.from_validated(validate_request(wire))
                    if request.screenshot is None and self.capture is not None:
                        try:
                            request = replace(request, screenshot=self.capture())
                        except Exception as error:  # no screen to show: the full table goes as text
                            self._emit({"type": "decision", "step": step, "phase": "capture_failed", "detail": str(error)[:200]})
                    self._emit({"type": "decision", "step": step, "phase": "full_table", "offered": len(candidates)})
                    decision = choose(self.model, request)
                    last_model = decision.model
                    self._emit_decided(step, decision, candidates, started, retry=True)
                    if decision.kind == "reobserve":
                        history.append({"selected_id": "reobserve", "outcome": "reobserve"})
                        continue
                    selected_id, low_confidence = decision.selected_id or "", self._low(decision)
                    if low_confidence:
                        top, margin = self._scores(decision, selected_id)
                        self._emit({"type": "decision", "step": step, "phase": "low_confidence", "selected_id": selected_id, "score": top, "margin": margin})

            # -- the screenshot tier: one text-only -> image re-ask ---------------------
            # A decision that could not settle WITHOUT the screen is re-asked once WITH it,
            # before the LLM escalation and before the caller's agent fallback. It only runs
            # when no image was attached to this step already, so providers that read one
            # every step are untouched.
            if self.screen_retry and request.screenshot is None and (decision.kind in {"abstain", "error"} or low_confidence):
                shot = self.capture_screen()
                if shot is not None:
                    self._emit({
                        "type": "decision",
                        "step": step,
                        "phase": "screen_retry",
                        "kind": decision.kind,
                        "selected_id": decision.selected_id,
                        "detail": "Abstained without the screen; re-asking with the image",
                    })
                    request = replace(request, screenshot=shot)
                    decision = choose(self.model, request)
                    last_model = decision.model
                    self._emit_decided(step, decision, candidates, started, retry=True)
                    if decision.kind == "reobserve":
                        history.append({"selected_id": "reobserve", "outcome": "reobserve"})
                        continue
                    selected_id, low_confidence = decision.selected_id or "", self._low(decision)
                    if low_confidence:
                        top, margin = self._scores(decision, selected_id)
                        self._emit({"type": "decision", "step": step, "phase": "low_confidence", "selected_id": selected_id, "score": top, "margin": margin})

            if low_confidence:
                history.append({"selected_id": selected_id, "outcome": "reobserve"})
                if self.escalate is None:
                    continue  # preserve the System 1-only retry policy

            if decision.kind in {"abstain", "error"} or low_confidence:
                escalated_id = None
                if self.escalate is not None:
                    if self.should_stop():
                        return RunResult("stopped", step, "Stopped by the user", last_model, history)
                    try:
                        escalated_id = self.escalate(
                            goal, before, [Candidate(row.id, row.description) for row in candidates],
                            [dict(row) for row in history], request.screenshot or None,
                        )
                    except Exception:
                        log.debug("decision escalation callback failed", exc_info=True)
                    if self.should_stop():
                        return RunResult("stopped", step, "Stopped by the user", last_model, history)
                if escalated_id == "reobserve":
                    history.append({"selected_id": "reobserve", "outcome": "reobserve"})
                    continue
                if isinstance(escalated_id, str) and escalated_id not in RESERVED_IDS and escalated_id in request.criteria:
                    selected_id, last_model = escalated_id, "llm"
                    self._emit({"type": "decision", "step": step, "phase": "escalated", "selected_id": selected_id, "model": last_model})
                elif decision.kind == "error":
                    why = f"{decision.reason} ({decision.detail})" if decision.detail else decision.reason
                    return RunResult("error", step, f"The model did not answer: {why}", last_model, history)
                else:
                    detail = "The model abstained" if not low_confidence else "No action selected after low confidence"
                    return RunResult("abstained", step, detail, last_model, history)

            if self.should_stop():
                return RunResult("stopped", step, "Stopped by the user", last_model, history)

            if selected_id == LOOK_AT_SCREEN_ID:
                # Selecting it acts on nothing: the caller captures the window and re-asks
                # the same table with the image (run(..., with_screen=True)).
                self._emit({"type": "decision", "step": step, "phase": "need_screen", "selected_id": LOOK_AT_SCREEN_ID})
                history.append({"selected_id": LOOK_AT_SCREEN_ID, "outcome": "need_screen"})
                return RunResult("need_screen", step, "The model asked to look at the screen", last_model, history)

            offered = next((candidate for candidate in candidates if candidate.id == selected_id), None)
            confirmed = False
            if offered is not None and offered.risk:
                description = offered.description
                confirmed = bool(self.confirm(f"Allow JevDive to {description[0].lower() + description[1:]}?")) if self.confirm else False
                if not confirmed:
                    self._emit({"type": "decision", "step": step, "phase": "denied", "selected_id": selected_id, "risk": sorted(offered.risk)})
                    return RunResult("denied", step, "The user did not allow the action", last_model, history)
                if self.should_stop():
                    return RunResult("stopped", step, "Stopped by the user", last_model, history)

            observation_id = before.snapshot_id or request.capture_id
            try:
                selected = guard.approve(observation_id, selected_id, candidates, confirmed=confirmed)
                executable = (
                    selected.tool is not None
                    or (selected.id == LEGACY_TYPE_ID and self.compose is not None)
                    or self._step_for(selected) is not None
                )
                if not executable:
                    raise GuardRejected("offered candidate is not executable")
                guard.consume(observation_id, selected_id)
            except GuardRejected as error:
                self._emit({"type": "decision", "step": step, "phase": "action_failed", "selected_id": selected_id, "detail": str(error)})
                history.append({"selected_id": selected_id, "outcome": "failed"})
                continue

            if selected.id.startswith("cua:"):
                outcome, browser = self._catalogue_step(selected, step, before, browser, history, last_model)
                if outcome is not None:
                    return outcome
                continue
            browser = None  # other actions may have changed the active tab or refs

            if selected.text_entry is not None or selected.id == LEGACY_TYPE_ID:
                outcome = self._type_text(goal, step, before, selected, history, last_model)
                if outcome is not None:
                    return outcome
                continue

            step_action = self._step_for(selected)
            if step_action is not None:
                kind, payload = step_action
                outcome = self._run_step(kind, payload, selected, step, before, pid, window_id, history, last_model)
                if outcome is not None:
                    return outcome
                continue

            self._emit({"type": "decision", "step": step, "phase": "acting", "selected_id": selected.id, "tool": selected.tool})
            try:
                self._call(selected.tool, dict(selected.arguments), timeout=30.0)
            except Exception as error:  # the driver refused or failed: the task carries on from a fresh look
                self._emit({"type": "decision", "step": step, "phase": "action_failed", "selected_id": selected.id, "detail": str(error)})
                history.append({"selected_id": selected.id, "outcome": "failed"})
                continue

            if selected.id == REVEAL_WINDOW_ID:
                if before.snapshot_id is not None:
                    invalidated_snapshots.add(before.snapshot_id)
                recovery = {"selected_id": selected.id, "outcome": "reveal_attempted"}
                history.append(recovery)
                pending_reveal = recovery, before.snapshot_id
                continue
            if selected.control is not None and selected.control.role_class == "text_input":
                # A click only attempts focus. A label change (e.g. suggestions
                # appearing) is not evidence of focus or task completion.
                history.append({"selected_id": selected.id, "outcome": "focus_attempted"})
                continue

            after = self.observe(pid, window_id)
            ok, detail = self.postcondition(before, after, selected)
            self._emit({"type": "decision", "step": step, "phase": "verified" if ok else "unverified", "selected_id": selected.id, "detail": detail})
            history.append({"selected_id": selected.id, "outcome": "verified" if ok else "no_change"})
            if ok:
                return RunResult("verified", step, detail, last_model, history)
        return RunResult("max_steps", self.max_steps, f"Nothing verified after {self.max_steps} steps", last_model, history)
