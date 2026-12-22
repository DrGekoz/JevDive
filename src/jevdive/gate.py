"""The conversational context gate: is this speech meant for JevDive?

One closed-choice decision runs before the main loop whenever the microphone is
listening and wake-word mode is off. The state is the last ~30 s of speech, the
focused window and the text of its controls, the current goal and the last
actions; the question is command / side-conversation / unclear. A spoken "Jev"
or "JevDive" forces command without asking the model; a confidence below 0.6 is
unclear. The same decision chain answers, so a provider failure resolves to
unclear (and the caller asks "Did you mean me?").
"""

from __future__ import annotations

import re
import time
from typing import Any, Mapping

from .decision.models import DecisionRequest, choose

WINDOW_SECONDS = 30.0
MIN_CONFIDENCE = 0.6
VERDICTS = ("command", "side-conversation", "unclear")
CANDIDATES = (
    {"id": "command", "description": "Addressed to JevDive: the speaker asks it to do something."},
    {"id": "side-conversation", "description": "Two other people talking, or speech not meant for JevDive."},
    {"id": "unclear", "description": "Not clear whether JevDive is being addressed."},
)
FORCE = re.compile(r"^\s*(?:hey\s+)?(?:jev\s*dive|jevdive|jev)\b[\s,.:;!-]*", re.IGNORECASE)


def split_force(text: str) -> tuple[bool, str]:
    """(the speaker named JevDive, the text without the name)."""
    value = str(text or "").strip()
    match = FORCE.match(value)
    if match is None:
        return False, value
    return True, value[match.end():].strip()


def rolling(entries: list[tuple[float, str]], now: float | None = None, window: float = WINDOW_SECONDS) -> list[str]:
    """The speech from the last window seconds."""
    current = time.monotonic() if now is None else now
    return [text for at, text in entries if current - at <= window]


def build_request(text: str, context: Mapping[str, Any]) -> dict[str, Any]:
    """The gate's closed-choice request (v1): one question, three candidate IDs."""
    recent = " | ".join(context.get("transcript") or []) or "(nothing said recently)"
    goal = (
        "You are the gate of a desktop agent called JevDive. Decide whether the newest speech is a command for JevDive, "
        "a side conversation, or unclear.\n"
        f"Recent speech (last 30 s): {recent}\n"
        f"Focused window: {context.get('window') or 'unknown'}\n"
        f"Window controls: {context.get('window_text') or '(none read)'}\n"
        f"Current goal: {context.get('goal') or '(none)'}\n"
        f"Last actions: {context.get('actions') or '(none)'}\n"
        f"Newest speech: {text}"
    )
    return {
        "schema": "cua.jev_choice_request_v1",
        "goal": goal[:4000],
        "capture_id": "gate",
        "regions": [],
        "history": [],
        "candidates": [dict(item) for item in CANDIDATES],
    }


def decide(model, text: str, context: Mapping[str, Any], min_confidence: float = MIN_CONFIDENCE) -> dict[str, Any]:
    """command, side-conversation or unclear - with the text when the name forced it."""
    forced, rest = split_force(text)
    if forced:
        return {"verdict": "command", "confidence": 1.0, "forced": True, "text": rest or str(text).strip()}
    # The gate asks its own closed question (command / side-conversation / unclear),
    # so it builds the request directly: validate_request() requires the agent loop's
    # reserved reobserve and abstain candidates, which the gate never offers.
    request = DecisionRequest.from_validated(build_request(text, context))
    result = choose(model, request)
    if result.kind == "error":
        return {"verdict": "unclear", "confidence": None, "error": result.reason or "model_error"}
    verdict = result.selected_id if result.selected_id in VERDICTS else "unclear"
    confidence = float(result.confidence or 0.0)
    if confidence < min_confidence:
        verdict = "unclear"
    return {"verdict": verdict, "confidence": confidence, "model": result.model}
