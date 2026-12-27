"""A written prompt is typed into the app the user was in; the bar only says where it went."""

from __future__ import annotations

import pytest

from jevdive import composer
from test_engine import Shell

PROMPT = "You are a senior copywriter. Write a landing page for a Melbourne mobile mechanic."


class Writer:
    def __call__(self, cfg, instruction, **kwargs):
        return {"text": PROMPT, "provider": "openai", "model": "m", "ms": 5, "switches": []}


def prompt_shell(monkeypatch, typed=None, fail=None):
    from jevdive.actions import Executor
    from jevdive.config import Config

    shell = Shell(cfg=Config(provider="openai", model="m", api_key="sk-test", modelless_actions=False))
    monkeypatch.setattr(composer, "compose", Writer())
    monkeypatch.setattr("jevdive.context.jevdive_in_front", lambda: False)
    monkeypatch.setattr("jevdive.context.focus_handle", lambda handle: None)

    def fake_type(self, text):
        if fail:
            raise RuntimeError(fail)
        typed.append(text)

    monkeypatch.setattr(Executor, "type_text", fake_type)
    shell.engine.context = {"window": "Codex", "handle": 4242}
    shell.engine.prompt_scope = lambda idea: "self"  # the decision model is exercised in test_prompt_scope.py
    return shell


def answer_of(shell, timeout=5):
    return shell.next("finished", timeout=timeout)["answer"]


def test_a_written_prompt_is_typed_into_the_app_not_printed_in_the_bar(monkeypatch):
    typed = []
    shell = prompt_shell(monkeypatch, typed=typed)
    shell.send(type="task.run", text="write me a prompt for a mobile mechanic landing page")
    answer = answer_of(shell)
    assert typed == [PROMPT]
    assert "typed" in answer.lower() and "into Codex" in answer
    assert "senior copywriter" not in answer  # the prompt text never lands in the bar
    assert shell.engine.running is False


def test_a_prompt_that_cannot_be_typed_still_lands_in_the_bar(monkeypatch):
    shell = prompt_shell(monkeypatch, typed=[], fail="no keyboard focus")
    shell.send(type="task.run", text="write me a prompt for a mobile mechanic landing page")
    answer = answer_of(shell)
    assert "senior copywriter" in answer  # the fallback keeps the old behaviour
