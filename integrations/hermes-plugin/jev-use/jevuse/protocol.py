"""The typed decision and escalation protocol shared by tools and adapters."""

import json
from typing import Literal, NotRequired, TypedDict

QuestionType = Literal["noul", "choice", "score"]
EscalationReason = Literal["writing", "open_ended", "oversized", "unsure", "unreachable"]
ConfidenceSource = Literal["reported", "estimated"]
State = str | dict[str, object] | list[object]
Options = list[str] | dict[str, str]
GateDecision = Literal["allow", "deny", "escalate"]


class NoulCriteria(TypedDict):
    true: str
    false: str


class Question(TypedDict):
    type: QuestionType
    question: str
    id: NotRequired[str]
    criteria: NotRequired[NoulCriteria]
    options: NotRequired[Options]
    levels: NotRequired[list[str]]


class Verdict(TypedDict):
    id: str
    type: QuestionType
    answer: str | int | float | None
    confidence: float
    confidenceFrom: NotRequired[ConfidenceSource]
    escalate: bool
    reason: NotRequired[EscalationReason]
    hint: NotRequired[str]
    distribution: NotRequired[dict[str, float]]
    legend: NotRequired[dict[str, str]]


class JudgeResult(TypedDict):
    verdicts: list[Verdict]
    escalated: bool
    backend: str
    model: str | None
    latencyMs: int


class GateAction(TypedDict):
    tool: str
    input: str | dict[str, object]
    description: NotRequired[str]


class GateResult(TypedDict):
    decision: GateDecision
    confidence: float
    backend: str
    reason: NotRequired[EscalationReason]
    hint: NotRequired[str]


REPORTED_CONFIDENCE_THRESHOLD = 0.5
ESTIMATED_CONFIDENCE_THRESHOLD = 0.4
DEFAULT_MAX_STATE_TOKENS = 30_000


def confidence_threshold_for(source: ConfidenceSource) -> float:
    return (REPORTED_CONFIDENCE_THRESHOLD if source == "reported"
            else ESTIMATED_CONFIDENCE_THRESHOLD)


def default_question_id(index: int) -> str:
    return f"q{index}"


def option_entries(options: Options) -> list[tuple[str, str]]:
    return list(options.items()) if isinstance(options, dict) else [(label, "") for label in options]


def serialize_state(state: State) -> str:
    return state if isinstance(state, str) else json.dumps(
        state, ensure_ascii=False, separators=(",", ":"), allow_nan=False,
    )


def estimate_tokens(state: State) -> int:
    # Upstream's 4 chars/token estimate uses JS UTF-16 code units.
    units = len(serialize_state(state).encode("utf-16-le", errors="surrogatepass")) // 2
    return (units + 3) // 4


def check(question: str, criteria: NoulCriteria | None = None, *, id: str | None = None) -> Question:
    result: Question = {"type": "noul", "question": question}
    if criteria is not None:
        result["criteria"] = dict(criteria)
    if id is not None:
        result["id"] = id
    return result


def pick(question: str, options: Options, *, id: str | None = None) -> Question:
    result: Question = {"type": "choice", "question": question,
                        "options": dict(options) if isinstance(options, dict) else list(options)}
    if id is not None:
        result["id"] = id
    return result


def rate(question: str, levels: list[str], *, id: str | None = None) -> Question:
    result: Question = {"type": "score", "question": question, "levels": list(levels)}
    if id is not None:
        result["id"] = id
    return result
