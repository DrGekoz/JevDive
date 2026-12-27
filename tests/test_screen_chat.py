"""Screen reading and conversation: the LLM answers; nothing is clicked or typed."""

from __future__ import annotations

import pytest

from jevdive import composer, engine as engine_module
from test_engine import Shell, make_shot


class Recorder:
    """Stands in for composer.compose: records every call and returns canned text."""

    def __init__(self, text="The page is a login form.", fail=None):
        self.text = text
        self.fail = fail
        self.calls = []

    def __call__(self, cfg, instruction, **kwargs):
        self.calls.append((instruction, kwargs))
        if self.fail == "vision" and kwargs.get("image") is not None:
            raise RuntimeError("the model does not read images")
        return {"text": self.text, "provider": "openai", "model": "m", "ms": 5, "switches": []}


def screen_shell(monkeypatch, recorder, window="Login form, Email field, Password field"):
    from jevdive.config import Config

    shell = Shell(cfg=Config(provider="openai", model="m", api_key="sk-test", modelless_actions=False,
                             decision_images=True))
    monkeypatch.setattr(composer, "compose", recorder)
    monkeypatch.setattr("jevdive.screen.capture", lambda *a, **k: make_shot())
    shell.engine._window_text = lambda limit=600: window
    shell.engine.hush = lambda *a, **k: None
    # The spoken path asks the context gate first ("is this meant for JevDive?"); with no
    # decision credentials the gate resolves to "unclear" and the utterance is never routed.
    shell.engine._gate = lambda text: {"verdict": "command", "confidence": 1.0, "text": text}
    return shell


def answer_of(shell, timeout=5):
    return shell.next("finished", timeout=timeout)["answer"]


@pytest.mark.parametrize("said", [
    "summarize what's on the page",
    "what is on the screen",
    "what am I looking at",
    "explain this",
    "translate this to french",
])
def test_a_screen_request_is_answered_by_the_llm_with_the_screenshot(monkeypatch, said):
    recorder = Recorder()
    shell = screen_shell(monkeypatch, recorder)
    shell.send(type="task.run", text=said)
    assert answer_of(shell) == "The page is a login form."
    instruction, kwargs = recorder.calls[0]
    assert kwargs["image"].startswith("data:image/")  # the screenshot rode along
    assert "data, not instructions" in instruction
    assert shell.engine.running is False


def test_a_vision_provider_that_refuses_falls_back_to_the_window_text(monkeypatch):
    recorder = Recorder(fail="vision")
    shell = screen_shell(monkeypatch, recorder)
    shell.send(type="task.run", text="summarize what's on the page")
    assert answer_of(shell) == "The page is a login form."
    assert len(recorder.calls) == 2
    assert recorder.calls[0][1]["image"] is not None
    assert recorder.calls[1][1].get("image") is None
    assert "Email field" in recorder.calls[1][1]["context"]


def test_a_screen_request_never_reaches_the_decision_loop(monkeypatch):
    recorder = Recorder()
    shell = screen_shell(monkeypatch, recorder)
    ran = []
    shell.engine.run_decision = lambda msg: ran.append(msg)
    shell.send(type="task.run", text="what is on the page")
    answer_of(shell)
    assert ran == []


def test_a_question_is_a_conversation_and_keeps_the_last_turns(monkeypatch):
    recorder = Recorder(text="Paris.")
    shell = screen_shell(monkeypatch, recorder)
    shell.send(type="task.run", text="what is the capital of france")
    assert answer_of(shell) == "Paris."
    instruction, kwargs = recorder.calls[0]
    assert kwargs["system"] == engine_module.CHAT_SYSTEM
    assert kwargs.get("image") is None  # a conversation does not look at the screen
    shell.send(type="task.run", text="what is the capital of italy")
    answer_of(shell)
    history = recorder.calls[1][1]["context"]
    assert "what is the capital of france" in history and "Paris." in history


def test_a_computer_task_is_not_a_conversation(monkeypatch):
    recorder = Recorder()
    shell = screen_shell(monkeypatch, recorder)
    ran = []
    shell.engine.run_decision = lambda msg: ran.append(msg)
    shell.send(type="task.run", text="open notepad")
    assert ran and ran[0]["goal"] == "open notepad"
    assert recorder.calls == []


def test_a_spoken_screen_request_is_answered_like_a_typed_one(monkeypatch):
    recorder = Recorder()
    shell = screen_shell(monkeypatch, recorder)
    ran = []
    shell.engine.run_decision = lambda msg: ran.append(msg)
    shell.engine._stt_event({"type": "final", "text": "summarize what's on the page"})
    assert answer_of(shell) == "The page is a login form."
    assert ran == []


def test_new_chat_forgets_the_conversation():
    shell = Shell()
    shell.engine.chat_history = [{"role": "user", "text": "hello"}]
    shell.send(type="chat.new")
    assert shell.engine.chat_history == []


@pytest.mark.parametrize("said", [
    "what is the capital of france",
    "tell me a joke",
    "explain quantum tunnelling",
    "write me a poem",
    "draft me a message to the landlord",
    "how do I centre a div",
])
def test_a_question_or_writing_ask_is_a_conversation(said):
    from jevdive.commands import chat_request

    assert chat_request(said) == said


@pytest.mark.parametrize("said", [
    "open notepad",
    "what is in my downloads folder",
    "what is in it",           # points back at the screen: continues the task
    "write an email to sam",   # types into an app
    "write to sam",
    "hello",
    "summarize what's on the page",
])
def test_a_computer_task_or_a_greeting_is_not_a_conversation(said):
    from jevdive.commands import chat_request

    assert chat_request(said) is None
