"""The context gate wired into the engine: what actually happens to spoken sentences."""

from __future__ import annotations

import sys

import pytest

from jevdive.decision.models import ModelScores
from test_engine import Shell


class GateModel:
    """A decision model that always answers the gate the same way."""

    name = "scripted"

    def __init__(self, command=0.05, side=0.9, unclear=0.05):
        self.scores = {"command": command, "side-conversation": side, "unclear": unclear}
        self.requests = []

    def score(self, request):
        self.requests.append(request)
        return ModelScores(dict(self.scores), self.name)


def gated(shell, model):
    """Wire the gate's model and record what the loop would have been asked to run."""
    ran = []
    shell.engine.decision_provider = (model if callable(model) else (lambda: model))
    shell.engine._window_text = lambda limit=600: "Notepad - Untitled"
    shell.engine.run_decision = lambda msg: ran.append(msg)
    return ran


def heard(shell, text):
    shell.engine._stt_event({"type": "final", "text": text})


def test_a_side_conversation_is_muted_runs_nothing_and_stays_in_the_context():
    shell = Shell()
    model = GateModel(side=0.9)
    ran = gated(shell, model)
    heard(shell, "did you see the game last night")
    assert shell.next("gate")["verdict"] == "side-conversation"
    assert shell.next("transcript")["muted"] is True
    assert ran == []
    assert "did you see the game last night" in [said for _, said in shell.engine.rolling_speech]
    assert len(model.requests) == 1  # one decision call for the sentence


def test_an_unclear_sentence_asks_and_yes_acts_on_the_original_sentence():
    shell = Shell()
    model = GateModel(unclear=0.9)
    ran = gated(shell, model)
    heard(shell, "open notepad")
    assert shell.next("gate")["verdict"] == "unclear"
    assert shell.next("status")["text"] == "Did you mean me?"
    assert shell.engine.gate_pending is not None
    assert ran == []
    heard(shell, "yes")
    assert ran == [{"goal": "open notepad"}]
    assert shell.engine.gate_pending is None


def test_no_drops_the_pending_sentence_and_runs_nothing():
    shell = Shell()
    model = GateModel(unclear=0.9)
    ran = gated(shell, model)
    heard(shell, "open notepad")
    shell.next("status")
    heard(shell, "no")
    muted = shell.next("transcript")
    assert muted["muted"] is True
    assert ran == []
    assert shell.engine.gate_pending is None


def test_after_ten_seconds_the_pending_sentence_is_dropped():
    shell = Shell()
    model = GateModel(unclear=0.9)
    ran = gated(shell, model)
    heard(shell, "open notepad")
    shell.next("status")
    shell.engine.gate_pending["until"] = 0.0  # the ten seconds are up
    heard(shell, "yes")
    assert ran == []
    # "yes" was treated as a fresh sentence for the gate, which says unclear again
    assert shell.engine.gate_pending["text"] == "yes"


@pytest.mark.skipif(sys.platform != "win32", reason="app names come from the Windows Start menu")
def test_a_forced_name_skips_the_gate_model_and_acts():
    shell = Shell()
    model = GateModel(side=0.9)  # would say side-conversation for anything else
    ran = gated(shell, model)
    heard(shell, "Jev, open notepad")
    assert shell.next("gate")["forced"] is True
    assert ran == [{"goal": "open notepad"}]
    assert model.requests == []


def test_a_gate_provider_error_asks_and_never_acts():
    shell = Shell()

    def broken():
        raise RuntimeError("provider down")

    ran = gated(shell, broken)
    heard(shell, "open notepad")
    event = shell.next("gate")
    assert event["verdict"] == "unclear" and event["error"]
    assert shell.next("status")["text"] == "Did you mean me?"
    assert ran == []


def test_an_allow_answer_bypasses_the_gate():
    shell = Shell()
    model = GateModel(side=0.9)
    ran = gated(shell, model)
    answers = []
    shell.engine.confirm_answer = lambda msg: answers.append(msg)
    shell.engine.asking = True
    shell.engine._voice_gate_open = True
    shell.engine._voice_gate_heard = True
    heard(shell, "granted")
    assert answers == [{"ok": True}]
    assert model.requests == []  # the gate never saw the answer
    assert ran == []


def test_a_partial_that_began_before_the_allow_prompt_never_approves():
    shell = Shell()
    model = GateModel(side=0.9)
    ran = gated(shell, model)
    answers = []
    shell.engine.confirm_answer = lambda msg: answers.append(msg)
    shell.engine.asking = True
    shell.engine.decision_running = True  # the loop is parked inside the Allow prompt
    shell.engine._voice_gate_open = True
    shell.engine._voice_gate_heard = False  # the speech started before the prompt
    heard(shell, "granted")
    assert answers == []
    assert model.requests == []  # asking: the gate is bypassed
    assert ran == []
    assert shell.engine._voice_gate_open is True  # the prompt is still waiting
