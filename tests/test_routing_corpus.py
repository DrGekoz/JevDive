"""Regression corpus: every routable utterance from testing and its route, pinned.

Each row that once went the wrong way lives here so the router cannot regress on it.
A new miss becomes a row here (the ``route`` telemetry event carries kind, action,
target, score and margin for every input).
"""

import sys

import pytest

from jevdive import route
from jevdive.config import Config

CFG = Config()

# (utterance, kind, action id or None, target or None)
CORPUS = [
    ("new tab", "table", "tab.new", None),
    ("Make a new tab", "table", "tab.new", None),
    ("close tab", "table", "tab.close", None),
    ("scroll down", "table", "scroll.down", None),
    ("copy", "table", "edit.copy", None),
    ("type hello world", "decision", None, None),
    ("write me a prompt for a landing page", "prompt", None, None),
]

# App names come from the Windows Start menu, so these rows only mean anything there.
WINDOWS_CORPUS = [
    ("open opera gx", "table", None, "opera gx"),
    ("Can you open Opera GX", "table", None, "Opera GX"),
    ("new tab in opera gx", "table", "tab.new", "opera gx"),
    ("make a new tab in opera gx", "table", "tab.new", "opera gx"),
]


@pytest.mark.parametrize("text,kind,action_id,target", CORPUS)
def test_the_route_is_what_the_corpus_says(text, kind, action_id, target):
    result = route.classify(text, CFG)
    assert result["kind"] == kind, (text, result)
    assert (result.get("action_id") or result.get("best_action_id")) == action_id, (text, result)
    assert result.get("target") == target, (text, result)


@pytest.mark.skipif(sys.platform != "win32", reason="app names come from the Windows Start menu")
@pytest.mark.parametrize("text,kind,action_id,target", WINDOWS_CORPUS)
def test_app_routes_are_what_the_corpus_says(text, kind, action_id, target):
    result = route.classify(text, CFG)
    assert result["kind"] == kind, (text, result)
    assert (result.get("action_id") or result.get("best_action_id")) == action_id, (text, result)
    assert result.get("target") == target, (text, result)


def test_a_typed_request_is_never_run_target_free():
    # "type hello" has to choose a field first: the modelless table must not type into whatever is focused.
    result = route.classify("type hello world", CFG)
    assert result["kind"] == "decision" and result.get("needs_target") is True


def test_a_fuzzy_hit_is_not_an_exact_table_hit():
    # Anything the scorer only guesses at is a decision-loop matter, never an instant run.
    for text in ("search elon musk", "what's on the screen", "flurb the wozzle"):
        result = route.classify(text, CFG)
        assert result["kind"] in {"fuzzy", "chat", "decision"}, (text, result)
        assert result["kind"] != "table"


def test_the_bare_tab_key_is_only_ever_the_key():
    result = route.classify("tab", CFG)
    assert result["kind"] == "table" and result.get("action_id") is None
