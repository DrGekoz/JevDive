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

from .guard import ActionGuard, GuardRejected
from .models import DecisionModel, DecisionRequest, DecisionResult, choose
from .native import NativeControl, NativeObservation, element_state, eligible_controls
from .native_roles import Platform
from .request import REQUEST_SCHEMA_V2, RESERVED_IDS, validate_request

log = logging.getLogger(__name__)

MAX_CANDIDATES = 24
HISTORY_LIMIT = 8
# The decision table can synthesise its own rows, so an empty accessibility tree is
# not a dead end (Opera GX exposes no controls at all). IDs are fixed prefixes the
# model cannot invent: the guard checks the selected ID against these exact rows.
LOOK_AT_SCREEN_ID = "look-at-screen"
KEY_PREFIX = "key:"
APP_PREFIX = "app:"
MAX_KEY_CANDIDATES = 6
MAX_APP_CANDIDATES = 2
ACTION_VERB: Mapping[str, str] = {
    "press": "Press",
    "toggle": "Toggle",
    "select": "Select",
    "open_menu": "Open menu",
    "set_text": "Type into",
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

    def observe(self, pid: int, window_id: int) -> NativeObservation:
        payload = self.driver.call(
            "get_window_state",
            {"pid": pid, "window_id": window_id, "tree_format": "elements", "include_screenshot": False, "session": self.session},
        )
        return NativeObservation.from_window_state(payload, expected_pid=pid, expected_window_id=window_id)

    def _key_candidates(self, goal: str) -> list[Candidate]:
        """Key sequences the goal's own words name, as ``key:<action id>`` rows.

        Scored on the id's words (heavily) and the normalised phrase's words, so
        "new tab" offers ``key:tab-new`` (ctrl+t) and "close tab" offers
        ``key:tab-close`` (ctrl+w) without the accessibility tree saying anything.
        """
        if self.press is None:
            return []
        wanted = _words(goal)
        if not wanted:
            return []
        scored: list[tuple[int, str, str, tuple[tuple[str, ...], ...]]] = []
        for action_id, done, keys, id_words, phrase_words in key_actions():
            shared = wanted & (id_words | phrase_words)
            if not shared:
                continue
            score = 2 * len(wanted & id_words) + len(wanted & phrase_words)
            if score < 2:  # one phrase word alone is too weak to offer a keystroke
                continue
            scored.append((score, action_id, done, keys))
        scored.sort(key=lambda row: (-row[0], row[1]))
        rows: list[Candidate] = []
        for _score, action_id, done, keys in scored[:MAX_KEY_CANDIDATES]:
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

    def candidates(self, observation: NativeObservation, window_id: int, goal: str = "") -> list[Candidate]:
        # The rows the runner synthesises itself come off the same ceiling as the
        # accessibility rows, so the table never grows past MAX_CANDIDATES.
        synthetic = self._key_candidates(goal) + self._app_candidates(goal)
        synthetic.append(Candidate(LOOK_AT_SCREEN_ID, "Look at the screen: capture it as an image and look again before choosing."))
        controls = eligible_controls(observation, self.platform).controls
        budget = max(0, self.max_candidates - len(synthetic))
        controls = _most_relevant(controls, goal)[:budget]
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
        rows.extend(synthetic)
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
            self._emit({"type": "decision", "step": step, "phase": "compose_failed", "detail": str(error)[:200]})
            history.append({"selected_id": "type-text", "outcome": "failed"})
            return None
        if not text:
            history.append({"selected_id": "type-text", "outcome": "failed"})
            return None
        if self.review is not None:  # the Allow gate shows the text and lets the user edit it
            edited = self.review(text)
            if edited is None:
                self._emit({"type": "decision", "step": step, "phase": "denied", "selected_id": "type-text"})
                return RunResult("denied", step, "The user did not allow the text", last_model, history)
            text = edited.strip() or text
        if self.should_stop():
            return RunResult("stopped", step, "Stopped by the user", last_model, history)
        self._emit({"type": "decision", "step": step, "phase": "acting", "selected_id": "type-text", "tool": self._type_tool(), "text": text[:200]})
        try:
            self.driver.call(
                self._type_tool(),
                {"pid": pid, "window_id": window_id, "text": text, "delivery_mode": "background"},
                timeout=60.0,
            )
        except Exception as error:
            self._emit({"type": "decision", "step": step, "phase": "action_failed", "selected_id": "type-text", "detail": str(error)[:200]})
            history.append({"selected_id": "type-text", "outcome": "failed"})
            return None
        after = self.observe(pid, window_id)
        candidate = Candidate("type-text", "Typed the composed text", tool=self._type_tool())
        ok, detail = self.postcondition(before, after, candidate)
        self._emit({"type": "decision", "step": step, "phase": "verified" if ok else "unverified", "selected_id": "type-text", "detail": detail})
        history.append({"selected_id": "type-text", "outcome": "verified" if ok else "no_change"})
        if ok:
            return RunResult("verified", step, detail, last_model, history)
        return None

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
        """One closed-candidate run. ``with_screen`` asks with the image on every step.

        A ``need_screen`` result means the model asked to look at the screen: the caller
        re-asks the same goal and history with ``with_screen=True``.
        """
        history = list(history) if history else []  # a call seeds the history of the last utterance
        last_model = ""
        guard = ActionGuard()
        for step in range(1, self.max_steps + 1):
            if self.should_stop():
                return RunResult("stopped", step - 1, "Stopped by the user", last_model, history)
            goal = self._apply_live_goal(goal, step, history)
            started = time.monotonic()
            before = self.observe(pid, window_id)
            # Both models pick from this table; the escalation callback gets its own list.
            candidates = [
                replace(candidate, arguments=MappingProxyType(dict(candidate.arguments)))
                for candidate in self.candidates(before, window_id, goal)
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
                            goal, before, list(candidates), [dict(row) for row in history], request.screenshot or None,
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
                    or (selected.id == "type-text" and self.compose is not None)
                    or self._step_for(selected) is not None
                )
                if not executable:
                    raise GuardRejected("offered candidate is not executable")
                guard.consume(observation_id, selected_id)
            except GuardRejected as error:
                self._emit({"type": "decision", "step": step, "phase": "action_failed", "selected_id": selected_id, "detail": str(error)})
                history.append({"selected_id": selected_id, "outcome": "failed"})
                continue

            if selected.id == "type-text":
                outcome = self._type_text(goal, step, before, pid, window_id, history, last_model)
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
                self.driver.call(selected.tool, dict(selected.arguments), timeout=30.0)
            except Exception as error:  # the driver refused or failed: the task carries on from a fresh look
                self._emit({"type": "decision", "step": step, "phase": "action_failed", "selected_id": selected.id, "detail": str(error)})
                history.append({"selected_id": selected.id, "outcome": "failed"})
                continue

            after = self.observe(pid, window_id)
            ok, detail = self.postcondition(before, after, selected)
            self._emit({"type": "decision", "step": step, "phase": "verified" if ok else "unverified", "selected_id": selected.id, "detail": detail})
            history.append({"selected_id": selected.id, "outcome": "verified" if ok else "no_change"})
            if ok:
                return RunResult("verified", step, detail, last_model, history)
        return RunResult("max_steps", self.max_steps, f"Nothing verified after {self.max_steps} steps", last_model, history)
