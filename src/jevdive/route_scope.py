"""Does this request need a particular window or field, or does it work on its own?

One closed-choice decision in front of the modelless table. A modelless action (a global
shortcut, opening an app) is only safe when nothing in it depends on which window is in
front or which text box has the cursor. "Open notepad" and "new tab" are the first kind.
Typing, searching or pasting into something is the second kind: the decision model has to
pick the window and the field via CUA, so the table must not fire. When the decision fails
or is unsure the answer is "needs-target" (fail closed: let the decision loop handle it).
"""

from __future__ import annotations

from typing import Any

from .decision.models import DecisionRequest, choose

MIN_CONFIDENCE = 0.6
VERDICTS = ("direct", "needs-target")
CANDIDATES = (
    {
        "id": "direct",
        "description": "The request works without any particular window, field or text box: opening or "
                       "launching an app, a global shortcut on whatever window is active (new tab, close "
                       "window, lock the screen), scrolling the current view.",
    },
    {
        "id": "needs-target",
        "description": "The request only works after JevDive decides which window is active and which "
                       "field, text box or control to act on (typing something somewhere, searching for "
                       "something, filling in a field, pasting into a box, clicking a control, "
                       "answering or replying to something on screen).",
    },
)


def build_request(text: str, hint: str = "") -> dict[str, Any]:
    """The scope question: window/field-agnostic, or must a model choose the target?"""
    goal = (
        "The user asked JevDive to do something. Decide whether the request needs a particular "
        "window or field.\n"
        "Choose 'direct' when it works as it stands with no target: launching an app, a global "
        "shortcut on whatever window is active, scrolling.\n"
        "Choose 'needs-target' when it can only work after choosing which window is active and "
        "which field or control receives the text, click or key (typing, searching, pasting, "
        "filling a field, replying to something).\n"
        + (f"The action the table matched: {hint}\n" if hint else "")
        + f"The request: {text}"
    )
    return {
        "schema": "cua.jev_choice_request_v1",
        "goal": goal[:4000],
        "capture_id": "route-scope",
        "regions": [],
        "history": [],
        "candidates": [dict(item) for item in CANDIDATES],
    }


def decide(model, text: str, hint: str = "", min_confidence: float = MIN_CONFIDENCE) -> str:
    """'direct' (the modelless table may run it) or 'needs-target' - needs-target when unsure."""
    try:
        request = DecisionRequest.from_validated(build_request(text, hint))
        result = choose(model, request)
    except Exception:
        return "needs-target"
    if getattr(result, "kind", "") == "error":
        return "needs-target"
    verdict = getattr(result, "selected_id", None)
    if verdict not in VERDICTS:
        return "needs-target"
    if float(getattr(result, "confidence", 0.0) or 0.0) < min_confidence:
        return "needs-target"
    return verdict
