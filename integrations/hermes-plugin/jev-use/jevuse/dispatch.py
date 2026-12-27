"""Deterministic screening, confidence checks, and pre-question routing."""

import math
from typing import Literal, NotRequired, TypedDict

from .protocol import (
    DEFAULT_MAX_STATE_TOKENS, EscalationReason, Question, State, Verdict,
    confidence_threshold_for, default_question_id, estimate_tokens, option_entries,
)


class SendableQuestion(TypedDict):
    index: int
    question: Question


class HandedBackQuestion(TypedDict):
    index: int
    verdict: Verdict


class ScreenedQuestions(TypedDict):
    sendable: list[SendableQuestion]
    handed_back: list[HandedBackQuestion]
    oversized: bool


def hand_back(question: Question, reason: EscalationReason, hint: str) -> Verdict:
    return {"id": question["id"], "type": question["type"], "answer": None,
            "confidence": 0, "escalate": True, "reason": reason, "hint": hint}


def _nonempty(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def why_unaskable(question: Question) -> str | None:
    if not _nonempty(question.get("question")):
        return "Empty question text."
    kind = question.get("type")
    if kind == "noul":
        criteria = question.get("criteria")
        if criteria is not None and (not isinstance(criteria, dict) or not all(
            _nonempty(criteria.get(key)) for key in ("true", "false")
        )):
            return "Noul criteria need both `true` and `false` meanings (or neither)."
    elif kind == "choice":
        options = question.get("options")
        if not isinstance(options, (list, dict)) or len(options) < 2:
            return "A choice needs at least two enumerated options."
        entries = option_entries(options)
        if any(not _nonempty(label) or not isinstance(meaning, str) for label, meaning in entries):
            return "Choice labels must be non-empty and meanings must be strings."
        if len({label for label, _ in entries}) != len(entries):
            return "Choice options must be distinct."
    elif kind == "score":
        levels = question.get("levels")
        if not isinstance(levels, list) or len(levels) < 2 or not all(map(_nonempty, levels)):
            return "A score needs at least two non-empty ordered level descriptions."
    else:
        return "Unknown question type; only noul, choice, and score are supported."
    return None


def screen_questions(state: State, questions: list[Question],
                     max_state_tokens: int = DEFAULT_MAX_STATE_TOKENS) -> ScreenedQuestions:
    identified: list[Question] = []
    for index, question in enumerate(questions):
        item = question.copy()
        if item.get("id") is None:
            item["id"] = default_question_id(index)
        identified.append(item)
    screened: ScreenedQuestions = {"sendable": [], "handed_back": [], "oversized": False}
    if estimate_tokens(state) > max_state_tokens:
        screened["oversized"] = True
        screened["handed_back"] = [
            {"index": index, "verdict": hand_back(question, "oversized",
                f"State exceeds ~{max_state_tokens} tokens; shrink it or take the question over.")}
            for index, question in enumerate(identified)
        ]
        return screened
    seen: set[str] = set()
    for index, question in enumerate(identified):
        ident = question["id"]
        if not _nonempty(ident):
            problem = "Question ids must be non-empty strings."
        elif ident in seen:
            problem = "Duplicate question id; ids key the batch and must be unique."
        else:
            seen.add(ident)
            problem = why_unaskable(question)
        if problem:
            screened["handed_back"].append({"index": index, "verdict": hand_back(
                question, "open_ended", problem,
            )})
        else:
            screened["sendable"].append({"index": index, "question": question})
    return screened


def is_probability(value: object) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and 0 <= value <= 1)


def _round4(value: float) -> float:
    return math.floor(value * 10_000 + 0.5) / 10_000


def certainty(probability: float) -> float:
    return _round4(min(1.0, max(0.0, 2 * abs(probability - 0.5))))


def margin(distribution: dict[str, float]) -> float:
    ranked = sorted(distribution.values(), reverse=True)
    first, second = (ranked + [0, 0])[:2]
    return _round4(min(1.0, max(0.0, first - second)))


def escalate_if_unsure(verdict: Verdict, override: float | None = None) -> Verdict:
    source = verdict.get("confidenceFrom", "estimated")
    threshold = confidence_threshold_for(source) if override is None else override
    if verdict["escalate"] or verdict["confidence"] >= threshold:
        return verdict
    answer = verdict["answer"]
    rendered = f"{answer:.3f}" if isinstance(answer, (int, float)) else str(answer)
    return {**verdict, "escalate": True, "reason": "unsure",
            "hint": f"Jev answered ({rendered}) at {source} confidence "
                    f"{verdict['confidence']:.2f} < {threshold}. Treat it as a prior, not a decision."}


class StepRoute(TypedDict):
    to: Literal["jev", "llm"]
    reason: NotRequired[Literal["writing", "open_ended"]]


def route(produces_content: bool, enumerable: bool) -> StepRoute:
    if produces_content:
        return {"to": "llm", "reason": "writing"}
    if not enumerable:
        return {"to": "llm", "reason": "open_ended"}
    return {"to": "jev"}
