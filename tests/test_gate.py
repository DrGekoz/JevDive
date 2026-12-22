"""The conversational context gate: is this speech meant for JevDive?"""

from __future__ import annotations

from jevdive import gate
from jevdive.decision.models import ModelScores


class Scripted:
    """A model that returns scripted probabilities, one per call."""

    name = "scripted"

    def __init__(self, *scores):
        self.scores = list(scores)
        self.requests = []

    def score(self, request):
        self.requests.append(request)
        pick = self.scores.pop(0) if len(self.scores) > 1 else self.scores[0]
        return pick(request) if callable(pick) else pick


def scores(command=0.1, side=0.8, unclear=0.1, confidence=None):
    return ModelScores(
        probabilities={"command": command, "side-conversation": side, "unclear": unclear},
        model="scripted",
        confidence=confidence,
    )


CONTEXT = {
    "transcript": ["hi how are you", "good thanks"],
    "window": "Notepad - Untitled",
    "window_text": "Text editor, Menu bar",
    "goal": "type hello",
    "actions": "type_text",
}


def test_the_name_forces_a_command_without_asking_the_model():
    assert gate.split_force("Jev, open Notepad") == (True, "open Notepad")
    assert gate.split_force("hey JevDive type hello") == (True, "type hello")
    assert gate.split_force("JevDive") == (True, "")
    assert gate.split_force("open Notepad") == (False, "open Notepad")
    assert gate.split_force("the jewelry store is open") == (False, "the jewelry store is open")


def test_a_forced_command_never_calls_the_model():
    model = Scripted(scores(side=0.9, command=0.05, unclear=0.05))
    result = gate.decide(model, "Jev, type hello", CONTEXT)
    assert result == {"verdict": "command", "confidence": 1.0, "forced": True, "text": "type hello"}
    assert model.requests == []


def test_the_rolling_window_keeps_only_the_last_thirty_seconds():
    entries = [(0.0, "old"), (69.5, "recent"), (71.0, "newest")]
    assert gate.rolling(entries, now=99.5) == ["recent", "newest"]
    assert gate.rolling([(0.0, "old")], now=30.0) == ["old"]
    assert gate.rolling([(0.0, "old")], now=30.5) == []


def test_the_request_carries_the_state_and_the_newest_speech():
    body = gate.build_request("open notepad", CONTEXT)
    assert body["schema"] == "cua.jev_choice_request_v1"
    assert body["capture_id"] == "gate"
    assert [c["id"] for c in body["candidates"]] == list(gate.VERDICTS)
    assert all(set(c) == {"id", "description"} for c in body["candidates"])
    goal = body["goal"]
    assert len(goal) <= 4000
    for piece in ("hi how are you | good thanks", "Notepad - Untitled", "Text editor", "type hello", "type_text", "Newest speech: open notepad"):
        assert piece in goal


def test_an_empty_context_still_makes_a_request():
    goal = gate.build_request("hello", {})["goal"]
    assert "(nothing said recently)" in goal
    assert "Focused window: unknown" in goal
    assert "Newest speech: hello" in goal


def test_a_confident_side_conversation_is_ignored():
    model = Scripted(scores(command=0.05, side=0.9, unclear=0.05))
    result = gate.decide(model, "did you see the game last night", CONTEXT)
    assert result["verdict"] == "side-conversation"
    assert result["confidence"] == 0.9
    assert len(model.requests) == 1


def test_a_confident_command_is_acted_on():
    model = Scripted(scores(command=0.85, side=0.1, unclear=0.05))
    assert gate.decide(model, "open notepad", CONTEXT)["verdict"] == "command"


def test_below_the_threshold_is_unclear_whatever_was_chosen():
    model = Scripted(scores(command=0.59, side=0.3, unclear=0.11, confidence=0.59))
    result = gate.decide(model, "open notepad", CONTEXT)
    assert result["verdict"] == "unclear"
    assert result["confidence"] == 0.59


def test_exactly_the_threshold_is_still_a_verdict():
    model = Scripted(scores(command=0.6, side=0.3, unclear=0.1, confidence=0.6))
    assert gate.decide(model, "open notepad", CONTEXT)["verdict"] == "command"


def test_a_model_error_resolves_to_unclear_and_never_acts():
    class Broken:
        name = "broken"

        def score(self, request):
            raise RuntimeError("provider down")

    result = gate.decide(Broken(), "open notepad", CONTEXT)
    assert result["verdict"] == "unclear"
    assert result["error"]


def test_malformed_scores_resolve_to_unclear():
    model = Scripted(ModelScores(probabilities={"command": 0.9}, model="scripted"))
    result = gate.decide(model, "open notepad", CONTEXT)
    assert result["verdict"] == "unclear"
    assert result["error"] == "model_error"


def test_the_threshold_can_be_raised_or_lowered():
    raised = Scripted(scores(command=0.7, side=0.2, unclear=0.1, confidence=0.7))
    assert gate.decide(raised, "open notepad", CONTEXT, min_confidence=0.8)["verdict"] == "unclear"
    lowered = Scripted(scores(command=0.5, side=0.4, unclear=0.1, confidence=0.5))
    assert gate.decide(lowered, "open notepad", CONTEXT, min_confidence=0.4)["verdict"] == "command"
