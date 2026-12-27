"""Screen, batch, and reassemble Jev verdicts in the caller's order."""

from time import monotonic

from .backends import Backend, BackendError, RawAnswer, UnconfiguredBackend
from .dispatch import certainty, escalate_if_unsure, hand_back, is_probability, margin, screen_questions
from .protocol import JudgeResult, Question, State, Verdict, option_entries
from .redact import redact_secrets


def _to_verdict(question: Question, raw: RawAnswer | None) -> Verdict:
    if not isinstance(raw, dict):
        return hand_back(question, "unreachable", "Jev returned no answer for this question.")

    def invalid() -> Verdict:
        return hand_back(question, "unreachable", "Jev returned an invalid answer for this question.")

    kind = question["type"]
    answer = raw.get("answer")
    reported = raw.get("confidence")
    if reported is not None and not is_probability(reported):
        return invalid()
    distribution = raw.get("distribution") if kind != "noul" else None
    if distribution is not None and (not isinstance(distribution, dict) or any(
        not isinstance(key, str) or not is_probability(value) for key, value in distribution.items()
    )):
        return invalid()
    if kind == "choice":
        labels = {label for label, _ in option_entries(question["options"])}
        if not isinstance(answer, str) or answer not in labels:
            return invalid()
        if distribution is not None and (distribution.keys() != labels
                                         or distribution[answer] != max(distribution.values())):
            return invalid()
    elif kind == "noul":
        if not is_probability(answer):
            return invalid()
    else:
        if (isinstance(answer, bool) or not isinstance(answer, (int, float))
                or not 0 <= answer <= len(question["levels"]) - 1):
            return invalid()
    estimated = certainty(answer) if kind == "noul" else margin(distribution or {})
    verdict: Verdict = {"id": question["id"], "type": kind, "answer": answer, "escalate": False,
                        "confidence": estimated if reported is None else reported,
                        "confidenceFrom": "estimated" if reported is None else "reported"}
    if distribution is not None:
        verdict["distribution"] = distribution
    if kind == "score":
        # Legend is the caller's scale. Never substitute a provider's labels.
        verdict["legend"] = {str(i): value for i, value in enumerate(question["levels"])}
    return verdict


def judge(backend: Backend | None, state: State, questions: list[Question],
          model: str | None = None, confidence_threshold: float | None = None) -> JudgeResult:
    """Return one verdict per input; provider failures only affect sendable questions."""
    if confidence_threshold is not None and not is_probability(confidence_threshold):
        raise ValueError("confidence_threshold must be a number between 0 and 1.")
    started = monotonic()
    screened = screen_questions(state, questions)
    by_index = {entry["index"]: entry["verdict"] for entry in screened["handed_back"]}
    if backend is None:
        backend = UnconfiguredBackend()
    name = backend.name
    selected_model = model or getattr(backend, "default_model", None)
    sendable = screened["sendable"]
    elapsed = None
    if sendable:
        try:
            response = backend.judge(state, [entry["question"] for entry in sendable], model=model)
            answers = response.get("answers")
            if not isinstance(answers, (list, tuple)):
                raise BackendError("Jev returned no ordered answer list.")
            returned_model = response.get("model")
            if isinstance(returned_model, str) and returned_model:
                selected_model = returned_model
            latency = response.get("latencyMs")
            if isinstance(latency, (int, float)) and not isinstance(latency, bool) and 0 <= latency <= 1e9:
                elapsed = round(latency)
            for position, entry in enumerate(sendable):
                raw = answers[position] if position < len(answers) else None
                verdict = _to_verdict(entry["question"], raw)
                by_index[entry["index"]] = escalate_if_unsure(verdict, confidence_threshold)
        except Exception as exc:
            # Don't echo provider bodies, URLs, or raw transport exceptions in the transcript.
            hint = (redact_secrets(str(exc)) if isinstance(exc, BackendError)
                    else "Jev backend failed or is unreachable.")
            for entry in sendable:
                by_index[entry["index"]] = hand_back(entry["question"], "unreachable", hint)
    verdicts = [by_index[index] for index in range(len(questions))]
    return {"verdicts": verdicts, "escalated": any(item["escalate"] for item in verdicts),
            "backend": name, "model": selected_model,
            "latencyMs": round((monotonic() - started) * 1000) if elapsed is None else elapsed}
