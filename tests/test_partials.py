"""Live partials: a partial steers the decision loop before the sentence ends, the final replaces it once."""

from __future__ import annotations

import json
import queue
import threading
import time

import pytest

from jevdive import stt_sidecar
from jevdive.config import Config
from jevdive.decision import DecisionRunner
from jevdive.engine import Engine
from test_decision import FakeDriver, Scripted, picks, state


def display(snapshot: str, value: int) -> dict:
    """One window state: a Display readout and two buttons."""
    return state(snapshot, [("Text", f"Display is {value}"), ("Button", "Seven"), ("Button", "Eight")])


def four_states() -> FakeDriver:
    """obs(0) click verify(0) | obs(0) click verify(7): the second step is the one that verifies."""
    return FakeDriver(display("s00000001", 0), display("s00000002", 0), display("s00000003", 0), display("s00000004", 7))


def feed(*updates):
    """A live() callable that serves one speech update per poll, then the last one again."""
    queue_ = list(updates)

    def live():
        if not queue_:
            return None
        return queue_.pop(0) if len(queue_) > 1 else queue_[0]

    return live


def transcript_markers(history) -> list[dict]:
    return [entry for entry in history if entry.get("selected_id") == "transcript"]


# -- the runner: a partial becomes the goal, the final replaces it ----------------


def test_the_loop_acts_on_a_partial_before_the_final_arrives():
    driver = four_states()
    model = Scripted(picks("ax:button:seven"))
    events = []
    live = feed(
        {"text": "press seven", "partial": True, "seq": 1},
        {"text": "press the seven button", "partial": False, "seq": 2},
    )
    runner = DecisionRunner(driver, model, on_event=events.append, live=live)
    result = runner.run("press the seven button", 10, 20)
    assert result.outcome == "verified" and len(driver.clicks) == 2
    # step 1 decided with the partial as its goal, before any final existed
    assert model.requests[0].goal == "press seven"
    assert model.requests[1].goal == "press the seven button"
    goals = [event for event in events if event.get("phase") == "goal"]
    assert [(goal["goal"], goal["partial"]) for goal in goals] == [
        ("press seven", True),
        ("press the seven button", False),
    ]
    markers = transcript_markers(result.history)
    assert markers == [{"selected_id": "transcript", "outcome": "final"}]


def test_a_late_partial_never_overwrites_the_final():
    driver = four_states()
    live = feed(
        {"text": "press seven", "partial": True, "seq": 1},
        {"text": "press the seven button", "partial": False, "seq": 2},
        {"text": "press the seven", "partial": True, "seq": 3},  # out of order, after the final
    )
    result = DecisionRunner(driver, Scripted(picks("ax:button:seven")), live=live).run("press the seven button", 10, 20)
    assert result.outcome == "verified"
    assert transcript_markers(result.history) == [{"selected_id": "transcript", "outcome": "final"}]


def test_a_final_that_matches_the_partial_is_still_noted_once():
    driver = four_states()
    live = feed(
        {"text": "press seven", "partial": True, "seq": 1},
        {"text": "press seven", "partial": False, "seq": 2},  # same words, now final
    )
    runner = DecisionRunner(driver, Scripted(picks("ax:button:seven")), live=live)
    result = runner.run("press seven", 10, 20)
    assert result.outcome == "verified"
    assert transcript_markers(result.history) == [{"selected_id": "transcript", "outcome": "final"}]


def test_one_seq_is_applied_once_and_an_unchanged_goal_is_not_re_announced():
    driver = four_states()
    events = []
    live = feed({"text": "press seven", "partial": True, "seq": 1})  # the same seq on every poll
    runner = DecisionRunner(driver, Scripted(picks("ax:button:seven")), on_event=events.append, live=live)
    result = runner.run("press seven", 10, 20)
    assert result.outcome == "verified"
    assert [event["goal"] for event in events if event.get("phase") == "goal"] == []  # the goal never changed
    assert transcript_markers(result.history) == [{"selected_id": "transcript", "outcome": "partial"}]


def test_without_live_speech_the_loop_is_unchanged():
    driver = FakeDriver(state("s00000001", [("Text", "Display is 0"), ("Button", "Seven")]), state("s00000002", [("Text", "Display is 7"), ("Button", "Seven")]))
    model = Scripted(picks("ax:button:seven"))
    result = DecisionRunner(driver, model).run("press seven", 10, 20)
    assert result.outcome == "verified" and model.requests[0].goal == "press seven"
    assert transcript_markers(result.history) == []


# -- the engine: which partial starts a run ----------------------------------------


class FakeSidecar:
    instances: list["FakeSidecar"] = []

    def __init__(self, model, *, on_event=None, binary_path=None):
        self.model, self.on_event = model, on_event
        self.started = self.stopped = False
        FakeSidecar.instances.append(self)

    def start(self):
        self.started = True
        return self

    def running(self):
        return self.started and not self.stopped

    def stop(self, timeout=5.0):
        self.stopped = True

    def select_model(self, model_id):
        self.model = model_id
        return True

    def status(self):
        return {"installed": True, "running": self.running(), "model": self.model, "exit_code": None, "error": ""}


def engine_shell(tmp_path, **cfg):
    events = queue.Queue()
    engine = Engine(Config(provider="openai", model="m", api_key="sk-test", **cfg), events.put, lambda e: None, save=lambda c: None)
    started = []
    engine.run_decision = lambda payload: started.append(payload) or {"started": True}
    return engine, started, events


def test_a_partial_starts_a_run_during_a_call(tmp_path):
    engine, started, _ = engine_shell(tmp_path)
    engine.call_active = True
    engine._stt_event({"type": "partial", "text": "press seven", "model": "x", "t": 1.0})
    assert started == [{"goal": "press seven"}]
    assert engine.live_transcript["partial"] is True


def test_a_partial_does_not_start_a_run_when_the_gate_decides(tmp_path):
    engine, started, _ = engine_shell(tmp_path)  # wake word off, no call: the gate decides on the final
    engine._stt_event({"type": "partial", "text": "press seven", "model": "x", "t": 1.0})
    assert started == [] and engine.live_transcript["text"] == "press seven"


def test_wake_word_mode_acts_on_a_partial_that_names_jev(tmp_path):
    engine, started, _ = engine_shell(tmp_path, wake_word=True)
    engine._stt_event({"type": "partial", "text": "hey there", "model": "x", "t": 1.0})
    assert started == []
    engine._stt_event({"type": "partial", "text": "Jev, press seven", "model": "x", "t": 1.2})
    assert started == [{"goal": "press seven"}]


def test_a_running_loop_is_not_restarted_by_the_final(tmp_path):
    engine, started, _ = engine_shell(tmp_path)
    engine.call_active = True
    engine.decision_running = True
    engine._stt_event({"type": "partial", "text": "press seven", "model": "x", "t": 1.0})
    engine._stt_event({"type": "final", "text": "press the seven button", "model": "x", "t": 2.0})
    assert started == []  # the running loop picks the text up through live_update
    assert engine.live_transcript == {"text": "press the seven button", "partial": False, "seq": 2}


def test_a_stt_event_carries_its_kind_without_clobbering_the_event_type(tmp_path):
    engine, _started, events = engine_shell(tmp_path)
    engine._stt_event({"type": "partial", "text": "press seven", "model": "x", "t": 1.0})
    got = events.get(timeout=2)
    assert got == {"type": "stt", "event": "partial", "text": "press seven", "model": "x", "t": 1.0}


# -- end to end: the engine acts on a partial, driven by the real decision work ----


class FakeDriverContext(FakeDriver):
    """The fake driver as the engine's `with Driver() as driver:` expects it, with click latency so
    the final can land while the first click is still in flight (a real click is never instant)."""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def call(self, name, arguments=None, timeout=60.0):
        result = super().call(name, arguments, timeout)
        if name == "click":
            time.sleep(0.25)
        return result


def test_the_engine_runs_the_loop_on_a_partial_and_the_final_settles_it(tmp_path, monkeypatch):
    """The whole path with the mock-style scripted provider: partial -> click -> final replaces it."""
    import jevdive.decision as decision

    driver = FakeDriverContext(*four_states().states)
    monkeypatch.setattr(decision, "Driver", lambda *a, **k: driver)
    events = queue.Queue()
    engine = Engine(Config(provider="openai", model="m", api_key="sk-test"), events.put, lambda e: None, save=lambda c: None)
    engine.call_active = True
    model = Scripted(picks("ax:button:seven"))
    engine.decision_provider = lambda: model
    monkeypatch.setattr(engine, "compose_text", lambda *a, **k: "")
    # the partial arrives first; the final only lands after the first click
    engine.live_transcript = {"text": "press seven", "partial": True, "seq": 1}
    engine.live_seq = 1
    seen = []

    def watch():
        for _ in range(400):
            if driver.clicks:
                seen.append(("clicked", engine.live_transcript["partial"]))
                engine._stt_event({"type": "final", "text": "press the seven button", "model": "x", "t": 2.0})
                return
            time.sleep(0.01)

    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()
    engine.run_decision({"goal": "press seven", "pid": 10, "window_id": 20})
    watcher.join(timeout=15)
    deadline = time.time() + 15
    while engine.decision_running and time.time() < deadline:
        time.sleep(0.05)
    assert seen == [("clicked", True)], "the loop never acted while the transcript was still a partial"
    assert not engine.decision_running
    assert model.requests[0].goal == "press seven"
    assert model.requests[1].goal == "press the seven button"
    assert transcript_markers(engine.call_history) == [{"selected_id": "transcript", "outcome": "final"}]
