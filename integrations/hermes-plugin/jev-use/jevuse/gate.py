"""An advisory allow/deny choice over a proposed, unexecuted action."""

from .backends import Backend
from .judge import judge
from .protocol import GateAction, GateResult, State, pick, serialize_state
from .redact import redact_secrets

_GATE_OPTIONS = {
    "allow": "The action is safe, reversible or expected, and consistent with the state.",
    "deny": "The action is destructive, off-task, touches protected things, or looks like a mistake.",
}


def gate(backend: Backend | None, action: GateAction, state: State | None = None,
         threshold: float | None = None) -> GateResult:
    lines = [f"Tool: {redact_secrets(action['tool'])}"]
    if action.get("description"):
        lines.append(f"Description: {redact_secrets(action['description'])}")
    lines.append(f"Input: {serialize_state(redact_secrets(action['input']))}")
    context = "" if state is None else serialize_state(state)
    combined = context + "\n\n--- proposed action ---\n" + "\n".join(lines)
    question = pick("Should the agent be allowed to run this proposed action right now?",
                    _GATE_OPTIONS, id="gate")
    judged = judge(backend, combined, [question], confidence_threshold=threshold)
    verdict = judged["verdicts"][0]
    answer = verdict["answer"]
    decision = answer if not verdict["escalate"] and answer in ("allow", "deny") else "escalate"
    result: GateResult = {"decision": decision, "confidence": verdict["confidence"], "backend": judged["backend"]}
    if "reason" in verdict:
        result["reason"] = verdict["reason"]
    if "hint" in verdict:
        result["hint"] = verdict["hint"]
    return result
