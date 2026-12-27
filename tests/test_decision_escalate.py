"""System 2 selection, the action guard and best-effort decision tracing."""

from __future__ import annotations

import base64
import json

import pytest

from jevdive.config import Config
from jevdive.decision import Candidate, DecisionRunner, ModelScores
from jevdive.decision.escalate import Escalation
from jevdive.decision.guard import ActionGuard, GuardRejected
from jevdive.decision.native import NativeObservation
from jevdive.decision.trace import JsonlTrace

from test_decision import FakeDriver, Scripted, picks, state

SEVEN = "ax:button:seven"
GOAL = "Press the Seven button"


def calculator(snapshot: str, display: int = 0) -> dict:
    return state(snapshot, [("Window", "Calculator"), ("Text", f"Display is {display}"), ("Button", "Seven")])


def test_escalation_sends_a_bounded_prompt_and_the_optional_image():
    seen = []

    def compose(cfg, instruction, **kwargs):
        seen.append((cfg, instruction, kwargs))
        return {"text": SEVEN}

    cfg = Config()
    on_switch = lambda switch: None
    escalation = Escalation(cfg, on_switch=on_switch, model_vision=True, compose=compose)
    payload = state("s1", [("Window", "Calculator")] + [("Text", f"Label {i:02d}") for i in range(42)])
    observation = NativeObservation.from_window_state(payload, expected_pid=10, expected_window_id=20)
    history = [{"selected_id": f"action-{i}", "outcome": "no_change"} for i in range(8)]
    screenshot = b"\x89PNG\r\n\x1a\n"
    candidate = Candidate(SEVEN, "Press Seven", tool="click", arguments={"element_token": "private-token"})

    assert escalation.ask(GOAL, observation, [candidate], history, screenshot) == SEVEN
    sent_cfg, instruction, options = seen[0]
    assert sent_cfg is cfg
    assert "Jev could not pick the next action" in instruction
    assert GOAL in instruction and f"{SEVEN} — Press Seven" in instruction
    context = options["context"]
    assert "Window: Calculator" in context
    assert "Label 00" in context and "Label 38" in context and "Label 40" not in context
    assert "action-2: no_change" in context and "action-7: no_change" in context
    assert "action-1: no_change" not in context
    assert "private-token" not in instruction + context
    header, encoded = options["image"].split(",", 1)
    assert header == "data:image/png;base64" and base64.b64decode(encoded) == screenshot
    assert options["max_tokens"] == 200 and options["temperature"] == 0.0
    assert options["model_vision"] is True and options["on_switch"] is on_switch


@pytest.mark.parametrize("reply,expected", [
    (SEVEN, SEVEN),
    (f"`{SEVEN}`", SEVEN),
    (f'1. "{SEVEN}"', SEVEN),
    (f"- '{SEVEN}'", SEVEN),
    ("reobserve", "reobserve"),
    ("abstain", "abstain"),
    ("I think maybe", None),
    (f"I think maybe {SEVEN}", None),
    ("ax:button:eight", None),
    (f"{SEVEN}\nabstain", None),
])
def test_escalation_accepts_only_one_exact_offered_id_or_a_control_word(reply, expected):
    escalation = Escalation(Config(), compose=lambda *args, **kwargs: {"text": reply})
    observation = NativeObservation.from_window_state(calculator("s1"), expected_pid=10, expected_window_id=20)
    assert escalation.ask(GOAL, observation, [Candidate(SEVEN, "Press Seven")], []) == expected


def test_escalation_swallows_provider_failure():
    def compose(*args, **kwargs):
        raise RuntimeError("provider unavailable")

    observation = NativeObservation.from_window_state(calculator("s1"), expected_pid=10, expected_window_id=20)
    assert Escalation(Config(), compose=compose).ask(GOAL, observation, [Candidate(SEVEN, "Press Seven")], []) is None


@pytest.mark.parametrize("pick,low_confidence", [
    (picks("abstain"), False),
    (ModelScores({}, "scripted"), False),
    (picks(SEVEN, reobserve=0.49), True),
])
def test_runner_escalates_to_an_offered_action_and_verifies_it(pick, low_confidence):
    driver = FakeDriver(calculator("s1"), calculator("s2", 7))
    model = Scripted(pick)
    events, traced, seen = [], [], []

    def escalate(goal, observation, candidates, history, screenshot):
        seen.append((goal, observation.snapshot_id, [c.id for c in candidates], history, screenshot))
        return SEVEN

    runner = DecisionRunner(
        driver, model, capture=lambda: b"screenshot", escalate=escalate,
        trace=traced.append, on_event=events.append,
    )
    result = runner.run(GOAL, 10, 20)

    assert result.outcome == "verified" and result.model == "llm"
    assert "Display is 7" in result.detail and driver.clicks[0]["element_token"] == "s1:2"
    assert [name for name, _ in driver.calls] == ["get_window_state", "click", "get_window_state"]
    assert [row["id"] for row in model.requests[0].candidates] == seen[0][2]
    assert seen[0][:2] == (GOAL, "s1") and seen[0][4] == b"screenshot"
    assert traced == events
    assert {"type": "decision", "step": 1, "phase": "escalated", "selected_id": SEVEN, "model": "llm"} in events
    phases = [event["phase"] for event in events]
    if low_confidence:
        assert seen[0][3] == [{"selected_id": SEVEN, "outcome": "reobserve"}]
        assert phases == ["decided", "low_confidence", "escalated", "acting", "verified"]
    else:
        assert seen[0][3] == []
        assert phases == ["decided", "escalated", "acting", "verified"]


def test_runner_still_abstains_without_escalation():
    driver = FakeDriver(calculator("s1"))
    assert DecisionRunner(driver, Scripted(picks("abstain"))).run(GOAL, 10, 20).outcome == "abstained"
    assert driver.clicks == []


@pytest.mark.parametrize("reply", [None, "abstain", "not-offered"])
def test_runner_never_dispatches_when_escalation_cannot_pick(reply):
    driver = FakeDriver(calculator("s1"))
    runner = DecisionRunner(driver, Scripted(picks("abstain")), escalate=lambda *args: reply)
    assert runner.run(GOAL, 10, 20).outcome == "abstained"
    assert driver.clicks == []


def test_runner_escalation_cannot_expand_the_offered_table():
    driver = FakeDriver(calculator("s1"))

    def escalate(goal, observation, candidates, history, screenshot):
        candidates.append(Candidate("added", "Unlisted action", tool="click"))
        return "added"

    runner = DecisionRunner(driver, Scripted(picks("abstain")), escalate=escalate)
    assert runner.run(GOAL, 10, 20).outcome == "abstained"
    assert driver.clicks == []


def test_runner_preserves_the_model_error_when_escalation_fails():
    driver = FakeDriver(calculator("s1"))

    def escalate(*args):
        raise RuntimeError("LLM unavailable")

    runner = DecisionRunner(driver, Scripted(ModelScores({}, "scripted")), escalate=escalate)
    result = runner.run(GOAL, 10, 20)
    assert result.outcome == "error" and "model_error" in result.detail
    assert driver.clicks == []


def test_runner_reobserves_on_escalation_without_discarding_history():
    driver = FakeDriver(calculator("s1"), calculator("s2"), calculator("s3", 7))
    model = Scripted(picks("abstain"), picks(SEVEN))
    runner = DecisionRunner(driver, model, escalate=lambda *args: "reobserve")

    result = runner.run(GOAL, 10, 20)
    assert result.outcome == "verified" and result.steps == 2
    assert model.requests[1].history == ({"selected_id": "reobserve", "outcome": "reobserve"},)
    assert len(driver.clicks) == 1 and driver.clicks[0]["element_token"] == "s2:2"


def test_runner_does_not_dispatch_after_stop_during_escalation():
    stopped = False

    def escalate(*args):
        nonlocal stopped
        stopped = True
        return SEVEN

    driver = FakeDriver(calculator("s1"))
    runner = DecisionRunner(driver, Scripted(picks("abstain")), escalate=escalate, should_stop=lambda: stopped)
    assert runner.run(GOAL, 10, 20).outcome == "stopped"
    assert driver.clicks == []


def test_escalated_risky_action_still_needs_confirmation():
    risky = "ax:button:delete-file"
    driver = FakeDriver(state("s1", [("Button", "Delete file")]))
    runner = DecisionRunner(driver, Scripted(picks("abstain")), escalate=lambda *args: risky)
    assert runner.run("Delete file", 10, 20).outcome == "denied"
    assert driver.clicks == []


def test_runner_logs_guard_rejection_and_never_replays_a_consumed_candidate():
    events = []
    driver = FakeDriver(calculator("s1"), refuse="background_unavailable")
    runner = DecisionRunner(driver, Scripted(picks(SEVEN)), on_event=events.append, max_steps=2)
    assert runner.run(GOAL, 10, 20).outcome == "max_steps"
    assert len(driver.clicks) == 1
    rejected = events[-1]
    assert rejected["phase"] == "action_failed" and "consumed" in rejected["detail"]


def test_guard_resolves_only_offered_ids_and_consumes_per_observation():
    guard = ActionGuard()
    safe = Candidate(SEVEN, "Press Seven")
    with pytest.raises(GuardRejected, match="offered"):
        guard.approve("s1", "not-offered", [safe], confirmed=True)
    with pytest.raises(GuardRejected, match="offered"):
        guard.approve("s1", SEVEN, [safe, safe])
    assert guard.approve("s1", SEVEN, [safe]) is safe
    guard.consume("s1", SEVEN)
    with pytest.raises(GuardRejected, match="consumed"):
        guard.approve("s1", SEVEN, [safe], confirmed=True)
    assert guard.approve("s2", SEVEN, [safe]) is safe
    guard.reset()
    assert guard.approve("s1", SEVEN, [safe]) is safe


def test_guard_requires_confirmation_for_risks_not_explicitly_allowed():
    risky = Candidate("delete", "Delete file", risk=frozenset({"destructive"}))
    unknown = Candidate("custom", "Click", risk=frozenset({"custom-risk"}))
    guard = ActionGuard()
    with pytest.raises(GuardRejected, match="risk"):
        guard.approve("s1", risky.id, [risky])
    with pytest.raises(GuardRejected, match="risk"):
        guard.approve("s1", unknown.id, [unknown])
    assert guard.approve("s1", risky.id, [risky], confirmed=True) is risky
    assert ActionGuard(allowed_risk=frozenset({"destructive"})).approve("s1", risky.id, [risky]) is risky
    assert ActionGuard(allow_unknown_risk=True).approve("s1", unknown.id, [unknown]) is unknown
    with pytest.raises(GuardRejected, match="risk"):
        ActionGuard(allow_unknown_risk=True).approve("s1", risky.id, [risky])


def test_jsonl_trace_appends_one_object_per_call(tmp_path):
    path = tmp_path / "nested" / "steps.jsonl"
    events = [{"type": "decision", "phase": "decided"}, {"phase": "verified", "detail": "Seven\n✓"}]
    for event in events:
        JsonlTrace(path)(event)

    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert [row["event"] for row in lines] == events
    assert all(isinstance(row["time"], (int, float)) for row in lines)


def test_jsonl_trace_swallows_write_failures(tmp_path):
    existing_file = tmp_path / "not-a-dir"
    existing_file.write_text("untouched", encoding="utf-8")
    JsonlTrace(existing_file / "steps.jsonl")({"phase": "decided"})
    assert existing_file.read_text(encoding="utf-8") == "untouched"
