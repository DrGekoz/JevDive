"""How a reply is shown: on the screen as an annotation, or in the bar.

Every finished reply goes through one closed-choice decision: text on screen, a pointer, a box, a
circle, an arrow, or `none` (printed in the bar instead). The model chooses the style only - the
geometry comes from what JevDive can see: the control the reply names, or the window in front. The
model never supplies coordinates, a target, or a colour.

Both halves are here: `decide()` (the closed table) and `place()` (drawing it through the overlay).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from .decision.models import DecisionRequest, choose

MIN_CONFIDENCE = 0.5
STYLES = ("text", "point", "box", "circle", "arrow", "none")
WITH_ANCHOR = ("text", "point", "box", "circle", "arrow", "none")
WITHOUT_ANCHOR = ("text", "none")
ACCENT = "#ff3b6b"
LABEL_MAX = 64

CANDIDATES = {
    "text": "Show the reply as text on screen: a caption on the desktop, no shape. The default for a "
            "sentence, a status, an answer to a question, anything with no single place it is about.",
    "point": "A pointer on screen at one spot the reply is talking about, with a short label. Use when the "
             "reply locates something the user should look at.",
    "box": "Draw a box around the control, region or window the reply is about, with a short label.",
    "circle": "Draw a circle around the single control the reply is about, with a short label.",
    "arrow": "Draw an arrow pointing at the control or region the reply is about, with a short label.",
    "none": "Draw nothing on screen and print the reply in JevDive's bar instead. Use for a long block of "
            "text (a written prompt, a list, code) that would not fit on screen.",
}


@dataclass(frozen=True)
class Anchor:
    """Where a reply points, in real screen pixels: left, top, right, bottom."""

    rect: tuple[int, int, int, int]
    label: str

    @property
    def centre(self) -> tuple[int, int]:
        left, top, right, bottom = self.rect
        return (left + right) // 2, (top + bottom) // 2

    @property
    def size(self) -> tuple[int, int]:
        left, top, right, bottom = self.rect
        return max(right - left, 24), max(bottom - top, 24)


def short(text: str) -> str:
    """One line for an overlay label: the first sentence, cut to a readable length."""
    line = re.sub(r"\s+", " ", str(text or "").strip()).split("\n", 1)[0]
    if len(line) <= LABEL_MAX:
        return line
    cut = line[: LABEL_MAX - 1].rsplit(" ", 1)[0] if " " in line[:LABEL_MAX] else line[: LABEL_MAX - 1]
    return cut + "..."


def styles_for(anchor: Anchor | None) -> tuple[str, ...]:
    return WITH_ANCHOR if anchor is not None else WITHOUT_ANCHOR


def build_request(answer: str, anchor: Anchor | None, window: str = "") -> dict[str, Any]:
    offered = styles_for(anchor)
    where = ""
    if anchor is not None:
        where = f'\nOn screen right now: "{anchor.label}".'
    if window:
        where += f"\nThe window in front is {window}."
    goal = (
        "JevDive has finished and has a reply for the user. Decide how to show it on screen.\n"
        "Choose 'text' for an ordinary sentence, status or answer.\n"
        "Choose 'box', 'circle' or 'arrow' when the reply is about one control, region or window that is "
        "on screen now - the shape is drawn around it, with a short label.\n"
        "Choose 'point' when the reply locates one spot the user should look at.\n"
        "Choose 'none' only when the reply is a long block that cannot be shown on screen "
        "(only 'text' and 'none' are offered when there is nothing on screen the reply is about)."
        f"{where}\n"
        f"The reply: {answer[:1500]}"
    )
    return {
        "schema": "cua.jev_choice_request_v1",
        "goal": goal[:4000],
        "capture_id": "annotate-answer",
        "regions": [],
        "history": [],
        "candidates": [{"id": style, "description": CANDIDATES[style]} for style in offered],
    }


def decide(model, answer: str, anchor: Anchor | None, window: str = "",
           min_confidence: float = MIN_CONFIDENCE) -> str:
    """The style for this reply - 'text' whenever the decision fails, is unsure, or invents a style."""
    offered = styles_for(anchor)
    try:
        request = DecisionRequest.from_validated(build_request(answer, anchor, window))
        result = choose(model, request)
    except Exception:
        return "text"
    if getattr(result, "kind", "") == "error":
        return "text"
    style = getattr(result, "selected_id", None)
    if style not in offered:
        return "text"
    if float(getattr(result, "confidence", 0.0) or 0.0) < min_confidence:
        return "text"
    return style


def place(overlay, style: str, answer: str, anchor: Anchor | None) -> str:
    """Draw `style` through the overlay and return the style actually used."""
    if overlay is None or not answer:
        return "none"
    if style == "none":
        return "none"
    if style not in STYLES or anchor is None and style != "text":
        style = "text"
    label = short(answer)
    try:
        if style == "text":
            overlay.say(answer)
            return "text"
        cx, cy = anchor.centre
        width, height = anchor.size
        if style == "box":
            overlay.annotate("box", {"x": cx, "y": cy, "w": width, "h": height}, label, ACCENT)
        elif style == "circle":
            overlay.annotate("circle", {"x": cx, "y": cy, "w": width, "h": height}, label, ACCENT)
        elif style == "arrow":
            start_y = anchor.rect[1] - 90 if anchor.rect[1] > 140 else anchor.rect[3] + 90
            overlay.annotate("arrow", {"x": cx, "y": start_y, "x2": cx, "y2": cy}, label, ACCENT)
        elif style == "point":
            overlay.point(cx, cy, label)
        overlay.say(answer)
        return style
    except Exception:
        return "none"
