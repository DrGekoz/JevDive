"""Call mode: one keypress opens a session, sentences keep coming, and it ends cleanly."""

from __future__ import annotations

from jevdive.decision.models import ModelScores
from test_engine import Shell, with_voice


class CommandModel:
    """A gate model that always says the sentence is a command."""

    name = "scripted"

    def score(self, request):
        return ModelScores({"command": 0.95, "side-conversation": 0.03, "unclear": 0.02}, self.name)


def in_a_call(shell):
    ran = []
    shell.engine.decision_provider = lambda: CommandModel()
    shell.engine._window_text = lambda limit=600: "Notepad - Untitled"
    shell.engine.run_decision = lambda msg: ran.append(msg)
    shell.send(type="call.start", id=1)
    shell.next("call")  # the event arrives before the reply
    assert shell.reply_to(1)["ok"] is True
    return ran


def heard(shell, text):
    shell.engine._stt_event({"type": "final", "text": text})


def test_starting_a_call_opens_the_microphone_and_announces_it():
    shell = Shell()
    with_voice(shell)
    shell.send(type="call.start", id=1)
    assert shell.next("call")["on"] is True
    assert shell.reply_to(1)["result"] == {"on": True}
    assert shell.engine.call_active is True
    assert shell.engine.recording is True  # the mic opens with the call
    shell.send(type="call.status", id=2)
    assert shell.reply_to(2)["result"] == {"on": True, "goal": "", "history": 0}


def test_two_sentences_in_one_call_each_run_without_another_keypress():
    shell = Shell()
    ran = in_a_call(shell)
    heard(shell, "open notepad")
    heard(shell, "type hello")
    assert ran == [{"goal": "open notepad"}, {"goal": "type hello"}]
    assert shell.engine.call_active is True  # the call stays open between tasks
    shell.send(type="call.status", id=3)
    assert shell.reply_to(3)["result"]["on"] is True


def test_a_new_sentence_while_a_task_runs_steers_it_instead_of_starting_another():
    shell = Shell()
    ran = in_a_call(shell)
    shell.engine.decision_running = True  # a task is mid-flight
    heard(shell, "now click the other one")
    assert ran == []  # no second task started
    assert shell.engine.live_update() == {"text": "now click the other one", "partial": False, "seq": shell.engine.live_seq}


def test_the_stop_command_ends_the_call_and_returns_to_idle():
    shell = Shell()
    ran = in_a_call(shell)
    shell.engine.decision_running = True
    shell.engine.decision_stop.clear()
    shell.send(type="task.stop", id=2)
    assert shell.next("call")["on"] is False
    assert shell.reply_to(2)["ok"] is True
    assert shell.engine.call_active is False
    assert shell.engine.decision_stop.is_set() is True  # a running task is told to stop
    shell.send(type="call.status", id=3)
    assert shell.reply_to(3)["result"]["on"] is False
    assert ran == []


def test_call_stop_clears_the_session():
    shell = Shell()
    in_a_call(shell)
    shell.engine.call_goal = "open notepad"
    shell.send(type="call.stop", id=2)
    assert shell.next("call")["on"] is False
    assert shell.reply_to(2)["result"] == {"on": False}
    assert shell.engine.call_active is False and shell.engine.call_goal == ""
    # stopping a call that is not open announces nothing
    shell.send(type="call.stop", id=3)
    assert shell.reply_to(3)["result"] == {"on": False}


def test_silence_leaves_the_call_open():
    shell = Shell()
    with_voice(shell, "")
    ran = in_a_call(shell)
    shell.engine._stt_event({"type": "final", "text": ""})
    shell.engine._stt_event({"type": "partial", "text": "   "})
    assert ran == []
    assert shell.engine.call_active is True
    shell.send(type="call.status", id=2)
    assert shell.reply_to(2)["result"]["on"] is True
