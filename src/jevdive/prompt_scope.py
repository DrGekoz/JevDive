"""What was asked for: JevDive writes the text itself, or a brief for an agent to execute?

One closed-choice decision in front of the prompt writer. "Write me an image prompt for a
cyberpunk cat" is JevDive's own work - it writes the image prompt and that is the answer. A
prompt for an agent is only what was asked for when the user says "agent" (or asks to prompt
one); the default when the decision fails or is unsure is "self", because doing the work is
always the smaller surprise than handing it to somebody the user never mentioned.
"""

from __future__ import annotations

import re
from typing import Any

from .decision.models import DecisionRequest, choose

MIN_CONFIDENCE = 0.6
VERDICTS = ("self", "agent")
CANDIDATES = (
    {
        "id": "self",
        "description": "JevDive writes the requested text itself: an image-generation prompt, a story, a "
                       "message, a caption, a description - the finished text the user asked for.",
    },
    {
        "id": "agent",
        "description": "The user wants a prompt for an AI coding agent to execute: a task brief with "
                       "steps, files and acceptance criteria.",
    },
)
SAYS_AGENT = re.compile(r"\b(?:agent|agents|coding agent|codex|claude code|opencode|cursor)\b", re.I)


def build_request(text: str) -> dict[str, Any]:
    """The scope question: who does the work - JevDive itself, or an agent the prompt is handed to."""
    goal = (
        "The user asked JevDive for a prompt. Decide who does the work.\n"
        "Choose 'self' when the user wants the finished text itself (an image-generation prompt, a "
        "story, a message, a caption, a description) - JevDive writes it.\n"
        "Choose 'agent' only when the user asked for a prompt for an AI coding agent to execute "
        "(they named an agent, or clearly want a task brief to hand to a coding agent).\n"
        f"The request: {text}"
    )
    return {
        "schema": "cua.jev_choice_request_v1",
        "goal": goal[:4000],
        "capture_id": "prompt-scope",
        "regions": [],
        "history": [],
        "candidates": [dict(item) for item in CANDIDATES],
    }


def decide(model, text: str, min_confidence: float = MIN_CONFIDENCE) -> str:
    """'self' (write it) or 'agent' (a prompt for an agent) - 'self' whenever unsure."""
    if SAYS_AGENT.search(str(text or "")):
        return "agent"
    try:
        request = DecisionRequest.from_validated(build_request(text))
        result = choose(model, request)
    except Exception:
        return "self"
    if getattr(result, "kind", "") == "error":
        return "self"
    verdict = getattr(result, "selected_id", None)
    if verdict not in VERDICTS:
        return "self"
    if float(getattr(result, "confidence", 0.0) or 0.0) < min_confidence:
        return "self"
    return verdict
