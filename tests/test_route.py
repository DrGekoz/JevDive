"""Regression coverage for the shared, bounded input router."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from jevdive import apps, commands, route
from jevdive.config import Config
from test_engine import Shell


@pytest.fixture(autouse=True)
def installed(monkeypatch):
    monkeypatch.setattr(apps, "_start_menu", lambda: [Path("Opera GX.lnk")])
    monkeypatch.setattr(apps, "quick_open", lambda text: ("opera gx", "opera.exe") if text.lower() == "open opera gx" else None)


def test_named_target_and_exact_commands():
    result = route.classify("new tab in opera gx", Config())
    assert result["kind"] == "table" and result["action_id"] == "tab.new"
    assert result["target"].lower() == "opera gx"
    opened = route.classify("can you open opera gx", Config())
    assert opened["kind"] == "table" and opened["open_app"]
    assert opened["target"] == "opera gx"
    assert route.classify("new tab", Config())["action_id"] == "tab.new"
    assert route.classify("scroll down a bit", Config())["action_id"] == "scroll.down"


def test_fuzzy_never_invents_action_ids_or_arguments():
    valid = {a.id for a in commands.ACTIONS}
    for said in ("make a tab", "new tab in opera gx", "zoom a little", "asdfg zzq"):
        result = route.classify(said, Config())
        assert result["action_id"] is None or result["action_id"] in valid
        assert set(result["candidates"]) <= valid
        assert "arguments" not in result
        if said == "make a tab" and result["action_id"]:
            action = next(a for a in commands.ACTIONS if a.id == result["action_id"])
            assert action.steps != [("press", ["tab"])]


def test_voice_final_uses_table():
    shell = Shell()
    shell.engine._gate = lambda text: {"verdict": "command", "text": text}
    called = []
    shell.engine.quick = lambda text: called.append(text) or "Opened a new tab."
    shell.engine.run_decision = lambda msg: pytest.fail("decision was called")
    shell.engine._stt_event({"type": "final", "text": "new tab"})
    assert called == ["new tab"]
    assert shell.next("finished")["answer"] == "Opened a new tab."


def test_target_focus_checks_title_and_falls_back(monkeypatch):
    from jevdive import context, windows
    shell = Shell()
    shell.engine.context = {"handle": 7}
    calls = []
    monkeypatch.setattr(windows, "enumerate_windows", lambda: [SimpleNamespace(handle=9, title="Opera GX")])
    monkeypatch.setattr(context, "focus_handle", calls.append)
    monkeypatch.setattr(context, "active_window_title", lambda: "Other app")
    shell.engine._focus_route_target("Opera GX")
    assert calls == [9, 7]


def test_text_that_lands_in_a_field_is_never_modelless(monkeypatch):
    """A request that must put text somewhere goes to the decision loop, never the instant table."""
    from jevdive import route as route_mod

    assert route_mod.classify("type hello world", Config())["kind"] == "decision"
    typed = route_mod.classify("type hello world", Config())
    assert typed["needs_target"] is True and typed["action_id"] is None
    assert route_mod.classify("open opera gx", Config())["kind"] == "table"
    assert route_mod.target_free([("press", ["ctrl", "t"])]) and not route_mod.target_free([("type", "x")])


def test_a_spoken_app_name_matches_the_longer_shortcut_name(monkeypatch):
    monkeypatch.setattr(apps, "_start_menu", lambda: [__import__("pathlib").Path("Opera GX Browser.lnk")])
    result = route.classify("new tab in opera gx", Config())
    assert result["kind"] == "table" and result["action_id"] == "tab.new"
    assert result["target"] == "opera gx"


def test_the_scope_model_decides_true_or_false_for_an_ambiguous_match():
    from jevdive.decision.models import ModelScores
    from jevdive import route_scope

    class Picker:
        name = "scripted"

        def __init__(self, top):
            self.top = top

        def score(self, request):
            return ModelScores({k: (0.9 if k == self.top else 0.1) for k in request.criteria}, self.name)

    assert route_scope.decide(Picker("direct"), "new tab in opera gx", "Opened a new tab.") == "direct"
    assert route_scope.decide(Picker("needs-target"), "new tab in opera gx") == "needs-target"
    assert route_scope.decide(object(), "search elon musk") == "needs-target"  # a broken model fails closed
