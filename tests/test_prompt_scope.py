"""Who does the work: JevDive writes the text itself, or a prompt for an agent to execute."""

from __future__ import annotations

from jevdive import prompt_scope
from jevdive.decision.models import ModelScores


class Picker:
    """A decision model that picks one candidate id with a fixed confidence."""

    name = "scripted"

    def __init__(self, top, confidence=0.9):
        self.top = top
        self.confidence = confidence

    def score(self, request):
        rest = (1.0 - self.confidence) / max(1, len(request.criteria) - 1)
        return ModelScores({k: (self.confidence if k == self.top else rest) for k in request.criteria}, self.name)


class Broken:
    name = "broken"

    def score(self, request):
        raise RuntimeError("no decision provider")


def test_an_image_prompt_is_written_by_jevdive_itself():
    """\"write an image prompt for a cyberpunk cat\" - the text itself, not a brief for an agent."""
    picked = []
    model = Picker("self")
    original = model.score

    def spy(request):
        picked.append(request)
        return original(request)

    model.score = spy
    assert prompt_scope.decide(model, "image prompt for a cyberpunk cat") == "self"
    assert picked, "the decision model was asked"
    assert "image-generation prompt" in picked[0].goal


def test_a_prompt_for_an_agent_only_when_the_user_says_agent():
    assert prompt_scope.decide(Picker("agent"), "a prompt for an agent to refactor the router") == "agent"
    assert prompt_scope.decide(Broken(), "prompt for the codex agent: add tests") == "agent"  # said agent
    assert prompt_scope.decide(Picker("agent"), "a cyberpunk cat image prompt") == "agent"  # the model's call
    assert prompt_scope.decide(Picker("self"), "prompt for codex") == "agent"  # named an agent


def test_an_unsure_or_failing_decision_writes_it_itself():
    assert prompt_scope.decide(Picker("self", confidence=0.55), "a cyberpunk cat image prompt") == "self"
    assert prompt_scope.decide(Picker("agent", confidence=0.55), "a cyberpunk cat image prompt") == "self"
    assert prompt_scope.decide(Broken(), "a cyberpunk cat image prompt") == "self"


def test_the_engine_uses_the_plain_writer_when_jevdive_does_the_work(monkeypatch):
    from jevdive import composer
    from jevdive.engine import PROMPT_WRITER, TEXT_WRITER, Engine
    from jevdive.actions import Executor
    from test_engine import Shell

    seen = []

    def fake_compose(cfg, instruction, **kwargs):
        seen.append(instruction)
        return {"text": "A cyberpunk cat on a neon rooftop, 35mm, teal and magenta.", "provider": "openai", "model": "m", "ms": 5, "switches": []}

    monkeypatch.setattr(composer, "compose", fake_compose)
    monkeypatch.setattr(Executor, "type_text", lambda self, text: True)
    monkeypatch.setattr("jevdive.context.jevdive_in_front", lambda: False)
    shell = Shell()
    shell.engine.decision_provider = lambda: Picker("self")
    shell.send(type="task.run", text="write an image prompt for a cyberpunk cat")
    answer = shell.next("finished", timeout=5)["answer"]
    assert seen == [TEXT_WRITER]
    assert "typed" in answer.lower() and "cyberpunk" not in answer.lower()

    shell2 = Shell()
    seen.clear()
    shell2.engine.prompt_scope = lambda idea: "agent"
    shell2.send(type="task.run", text="write a prompt for an agent to add tests to the router")
    shell2.next("finished", timeout=5)
    assert seen == [PROMPT_WRITER]
