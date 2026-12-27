"""The engine hands the decision runner the LLM escalation and a JSONL trace."""

from __future__ import annotations

import json

from jevdive.decision.runner import RunResult
from test_engine import Shell


def capture_runner(monkeypatch):
    import jevdive.decision as decision

    seen = {}

    class StubRunner:
        def __init__(self, *a, **k):
            seen.update(k)

        def run(self, *a, **k):
            return RunResult("abstained", 1, "The model abstained", "jev", [])

    class StubDriver:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(decision, "DecisionRunner", StubRunner)
    monkeypatch.setattr(decision, "Driver", StubDriver)
    return seen


def test_a_ready_llm_escalates_an_abstention_from_the_same_candidate_table(monkeypatch):
    shell = Shell()
    seen = capture_runner(monkeypatch)
    shell.engine._decision_work("press Seven", 10, 20)
    assert callable(seen["escalate"])  # System 2 gets the closed table, never a tool call
    assert callable(seen["trace"])


def test_without_a_ready_llm_there_is_no_escalation(monkeypatch):
    from jevdive.config import Config

    shell = Shell(cfg=Config())  # no provider, no key: nothing to escalate to
    seen = capture_runner(monkeypatch)
    shell.engine._decision_work("press Seven", 10, 20)
    assert seen["escalate"] is None


def test_the_trace_file_records_the_steps_as_jsonl(monkeypatch, tmp_path):
    from jevdive.decision.trace import JsonlTrace

    path = tmp_path / "trace.jsonl"
    trace = JsonlTrace(path)
    trace({"phase": "step", "selected_id": "ax:button:seven", "outcome": "changed"})
    trace({"phase": "done", "outcome": "done"})
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert [line["event"]["phase"] for line in lines] == ["step", "done"]
    assert lines[0]["event"]["selected_id"] == "ax:button:seven"
    assert isinstance(lines[0]["time"], float)


def test_a_trace_that_cannot_write_never_stops_a_task(tmp_path):
    from jevdive.decision.trace import JsonlTrace

    trace = JsonlTrace(tmp_path)  # a directory, not a file: writing fails
    trace({"phase": "step"})  # must not raise
