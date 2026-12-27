"""Offline tests: no provider credentials, gateway, or shell execution required."""

import importlib.util
import types
import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

_ROOT = Path(__file__).resolve().parents[1]
# The plugin directory name ("jev-use") cannot be imported and __init__ uses relative
# imports, so load it under a synthetic parent package.
_PARENT = "jev_use_plugin_pkg"
_parent = types.ModuleType(_PARENT)
_parent.__path__ = [str(_ROOT.parent)]
sys.modules[_PARENT] = _parent
_SPEC = importlib.util.spec_from_file_location(
    f"{_PARENT}.jev_use", _ROOT / "__init__.py", submodule_search_locations=[str(_ROOT)],
)
plugin = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = plugin
_SPEC.loader.exec_module(plugin)

from jev_use_plugin_pkg.jev_use.jevuse.backends import MockBackend, create_backend
from jev_use_plugin_pkg.jev_use.jevuse.dispatch import certainty, margin, route, screen_questions, why_unaskable
from jev_use_plugin_pkg.jev_use.jevuse.gate import gate
from jev_use_plugin_pkg.jev_use.jevuse.judge import judge
from jev_use_plugin_pkg.jev_use.jevuse.protocol import check, estimate_tokens, pick, rate, serialize_state
from jev_use_plugin_pkg.jev_use.jevuse.redact import REDACTED, redact_secrets


class FakeBackend:
    name = "fake"
    default_model = "fixture"

    def __init__(self, answers=None, fail=False):
        self.answers = answers or []
        self.fail = fail
        self.calls = []

    def judge(self, state, questions, model=None):
        self.calls.append((state, questions, model))
        if self.fail:
            raise ConnectionError("simulated offline backend")
        return {"answers": self.answers, "model": model or "fixture-revision", "latencyMs": 12}


def test_builders_and_routing():
    criteria = {"true": "exit code 0", "false": "nonzero exit code"}
    assert check("Passed?", criteria, id="pass") == {
        "type": "noul", "question": "Passed?", "criteria": criteria, "id": "pass",
    }
    assert pick("What next?", {"go": "continue", "stop": "end"}) == {
        "type": "choice", "question": "What next?", "options": {"go": "continue", "stop": "end"},
    }
    assert rate("Priority?", ["low", "high"])["levels"] == ["low", "high"]
    assert serialize_state({"ok": True}) == '{"ok":true}'
    assert estimate_tokens("12345") == 2
    assert estimate_tokens("a🧪aa") == 2  # UTF-16 parity with upstream
    assert route(produces_content=True, enumerable=True) == {"to": "llm", "reason": "writing"}
    assert route(False, False) == {"to": "llm", "reason": "open_ended"}
    assert route(False, True) == {"to": "jev"}
    assert certainty(0.7) == 0.4
    assert margin({"first": 0.81, "second": 0.19}) == 0.62


def test_screen_duplicates_and_open_ended_questions():
    questions = [check("Passed?", id="q1"), check("Complete?"), pick("Which?", ["one"]),
                 rate("How much?", []), pick("Which?", ["same", "same"]),
                 check("Is it ready?", {"true": "green"}), check("   ")]
    screened = screen_questions("small state", questions)
    assert not screened["oversized"]
    assert [entry["index"] for entry in screened["sendable"]] == [0]
    assert [entry["index"] for entry in screened["handed_back"]] == list(range(1, 7))
    assert all(entry["verdict"]["reason"] == "open_ended" for entry in screened["handed_back"])
    assert "Duplicate" in screened["handed_back"][0]["verdict"]["hint"]
    assert why_unaskable(pick("Which?", {"one": "1", "two": "2"})) is None
    assert "id" not in questions[1]


def test_oversized_state_is_never_sent():
    fake = FakeBackend(fail=True)
    result = judge(fake, "x" * 120_001, [check("Passed?"), pick("Which?", [])])
    assert not fake.calls
    assert result["escalated"]
    assert [v["reason"] for v in result["verdicts"]] == ["oversized", "oversized"]


def test_judge_batches_valid_questions_and_restores_order():
    fake = FakeBackend([{"answer": 0.9}, {"answer": "hold", "confidence": 0.45,
                                         "distribution": {"go": 0.3, "hold": 0.7}},
                        {"answer": 1.5, "distribution": {"0": 0.05, "1": 0.4, "2": 0.55}}])
    result = judge(fake, {"known": True}, [check("Passed?"), pick("Which?", []),
                   pick("Next?", ["go", "hold"]), rate("How much?", ["low", "medium", "high"])],
                   model="pinned")
    assert len(fake.calls) == 1
    state, sent, model = fake.calls[0]
    assert state == {"known": True} and model == "pinned"
    assert [q["id"] for q in sent] == ["q0", "q2", "q3"]
    assert (result["backend"], result["model"], result["latencyMs"]) == ("fake", "pinned", 12)
    first, screened, choice, score = result["verdicts"]
    assert first["confidence"] == 0.8 and first["confidenceFrom"] == "estimated" and not first["escalate"]
    assert screened["reason"] == "open_ended"
    assert choice["answer"] == "hold" and choice["confidenceFrom"] == "reported" and choice["reason"] == "unsure"
    assert score["answer"] == 1.5 and score["confidence"] == 0.15 and score["reason"] == "unsure"
    assert score["legend"] == {"0": "low", "1": "medium", "2": "high"}
    assert result["escalated"]


def test_unreachable_escalates_sendable_questions_and_preserves_screening():
    result = judge(FakeBackend(fail=True), "state", [check("Done?"), rate("Priority?", [])])
    assert [v["reason"] for v in result["verdicts"]] == ["unreachable", "open_ended"]
    assert all(v["answer"] is None and v["confidence"] == 0 and "confidenceFrom" not in v
               for v in result["verdicts"])
    assert judge(create_backend({}), "state", [check("Ready?")])["backend"] == "unconfigured"
    assert judge(create_backend({}), "state", [check("Ready?")])["verdicts"][0]["reason"] == "unreachable"


def test_missing_and_invalid_answers_do_not_replace_valid_answers():
    result = judge(FakeBackend([{"answer": 1}, {"answer": "invented", "confidence": 1}]), "state",
                   [check("First?"), pick("Second?", ["a", "b"]), check("Third?")])
    assert result["verdicts"][0]["answer"] == 1 and not result["verdicts"][0]["escalate"]
    assert [v["reason"] for v in result["verdicts"][1:]] == ["unreachable", "unreachable"]


def test_gate_allow_deny_unsure_and_unreachable():
    action = {"tool": "terminal", "input": {"command": "touch scratch.txt"}}
    for value in ("allow", "deny"):
        result = gate(FakeBackend([{"answer": value, "confidence": 0.9}]), action, "test task")
        assert result == {"decision": value, "confidence": 0.9, "backend": "fake"}
    weak = FakeBackend([{"answer": "deny", "confidence": 0.55}])
    assert gate(weak, action, threshold=0.7)["reason"] == "unsure"
    assert gate(weak, action, threshold=0.7)["decision"] == "escalate"
    assert gate(weak, action, threshold=0)["decision"] == "deny"
    result = gate(FakeBackend(fail=True), action)
    assert result["decision"] == "escalate" and result["reason"] == "unreachable"
    result = gate(FakeBackend([{"answer": "other", "confidence": 1}]), action)
    assert result["decision"] == "escalate" and result["reason"] == "unreachable"


def test_redacts_before_sending_gate_action():
    fake = FakeBackend([{"answer": "allow", "confidence": 1}])
    action = {"tool": "terminal", "description": "password='a space secret'", "input": {
        "command": "curl -H 'Authorization: Bearer sample-auth' https://name:sample-pass@example.invalid",
        "api_key": "raw-credential", "other": ["--token=example-token-value", "$KEEP_TOKEN"],
    }}
    gate(fake, action, "caller context")
    sent = fake.calls[0][0]
    assert all(value not in sent for value in ("a space secret", "sample-auth", "sample-pass",
                                               "raw-credential", "example-token-value"))
    encoded_input = sent.split("\nInput: ", 1)[1]
    scrubbed = json.loads(encoded_input)
    assert scrubbed["api_key"] == REDACTED
    assert scrubbed["other"] == ["--token=[redacted]", "$KEEP_TOKEN"]
    assert "example.invalid" in scrubbed["command"]
    assert REDACTED in sent and sent.startswith("caller context")
    assert action["input"]["api_key"] == "raw-credential"
    assert redact_secrets('curl --token "$LIVE_TOKEN"') == 'curl --token "$LIVE_TOKEN"'


def test_backend_selection_is_keyless_for_mock_and_reads_env_each_time():
    all_keys = {"TYPESAFE_API_KEY": "one", "OPENROUTER_API_KEY": "two", "AI_GATEWAY_API_KEY": "three"}
    with patch.dict(os.environ, all_keys, clear=True):
        assert create_backend().name == "typesafe"
        os.environ.pop("TYPESAFE_API_KEY")
        assert create_backend().name == "openrouter"
        os.environ.pop("OPENROUTER_API_KEY")
        assert create_backend().name == "vercel"
        os.environ.pop("AI_GATEWAY_API_KEY")
        assert create_backend().name == "unconfigured"
        os.environ["OPENJEV_BASE_URL"] = "http://127.0.0.1:8010/v1"
        assert create_backend().name == "local"
        assert create_backend().url == "http://127.0.0.1:8010/v1/systemone"
        os.environ["JEV_BACKEND"] = "mock"
        assert isinstance(create_backend(), MockBackend)
    assert isinstance(create_backend({**all_keys, "JEV_BACKEND": "mock"}), MockBackend)


def test_mock_is_deterministic_and_reports_confidence_provenance():
    questions = [check("Ready?"), pick("Which?", ["a", "b"]), rate("Priority?", ["low", "high"])]
    a = judge(MockBackend(), "fixture state", questions)
    b = judge(create_backend({"JEV_BACKEND": "mock"}), "fixture state", questions)
    assert a["model"] == "jev-mock" and a["verdicts"] == b["verdicts"]
    assert [v["confidenceFrom"] for v in a["verdicts"]] == ["estimated", "reported", "reported"]
    assert a["verdicts"][1]["answer"] in {"a", "b"}
    assert judge(MockBackend({"ready": {"answer": 1}}), "state", [check("Ready?", id="ready")])["verdicts"][0]["answer"] == 1


def test_native_wire_for_typesafe_openrouter_and_local():
    backends_module = f"{_SPEC.name}.jevuse.backends"
    for env, url, model, auth in (
        ({"TYPESAFE_API_KEY": "one"}, "https://api.typesafe.ai/v1/systemone", "jev-latest", "Bearer one"),
        ({"OPENROUTER_API_KEY": "two"}, "https://openrouter.ai/api/alpha/decisions", "typesafe/jev-latest", "Bearer two"),
        ({"TYPESAFE_BASE_URL": "http://127.0.0.1:8009/"}, "http://127.0.0.1:8009/v1/systemone", "jev-latest", None),
    ):
        with patch(f"{backends_module}._post_json", return_value={"model": "resolved", "answers": {
            "choice": {"type": "choice", "choice": "yes", "probabilities": {"yes": 0.9, "no": 0.1}},
            "claim": {"type": "noul", "noul": 0.9, "confidence": None},
        }}) as transport:
            result = judge(create_backend(env), {"value": 1}, [check("Ready?", id="claim"),
                           pick("Which?", ["yes", "no"], id="choice")])
        target, headers, body, _ = transport.call_args.args
        assert target == url and headers.get("Authorization") == auth
        assert body == {"model": model, "state": {"value": 1}, "questions": {
            "claim": {"type": "noul", "instructions": "Ready?"},
            "choice": {"type": "choice", "instructions": "Which?", "criteria": {"yes": "yes", "no": "no"}},
        }}
        assert result["model"] == "resolved"
        assert [v["answer"] for v in result["verdicts"]] == [0.9, "yes"]
        assert [v["confidenceFrom"] for v in result["verdicts"]] == ["estimated", "estimated"]


def test_vercel_wire_and_out_of_band_confidence():
    with patch(f"{_SPEC.name}.jevuse.backends._post_json", return_value={
        "answers": {"q0": {"type": "boolean", "probability": 0.95},
                    "q1": {"type": "score", "score": 0.6, "probabilities": {"0": 0.4, "1": 0.6}}},
        "providerMetadata": {"typesafe": {"confidence": {"q1": 0.78}}},
    }) as transport:
        result = judge(create_backend({"AI_GATEWAY_API_KEY": "test-key"}), "state",
                       [check("Ready?"), rate("How urgent?", ["low", "high"])], model="pinned-model")
    url, headers, body, _ = transport.call_args.args
    assert url == "https://ai-gateway.vercel.sh/v4/ai/evaluation-model"
    assert headers == {"Authorization": "Bearer test-key", "ai-model-id": "pinned-model",
                       "ai-gateway-protocol-version": "0.0.1", "ai-evaluation-model-specification-version": "4"}
    assert "model" not in body
    assert body["questions"]["q0"]["type"] == "boolean"
    assert body["questions"]["q1"]["criteria"] == ["low", "high"]
    assert [v["confidenceFrom"] for v in result["verdicts"]] == ["estimated", "reported"]
    assert result["verdicts"][1]["confidence"] == 0.78


class FakeContext:
    def __init__(self, fail_tool=False):
        self.enabled = False
        self.fail_tool = fail_tool
        self.tools = {}
        self.hooks = {}
        self.skills = {}

    def get_config(self, key, default):
        return self.enabled if key == "gate_enabled" else default

    def register_tool(self, name, toolset, schema, handler, **kwargs):
        if self.fail_tool and name == "jev_judge":
            raise RuntimeError("registration fixture")
        assert schema["name"] == name and toolset == "jev-use"
        self.tools[name] = handler

    def register_hook(self, name, handler):
        self.hooks[name] = handler

    def register_skill(self, name, skill_path, description):
        self.skills[name] = (skill_path, description)


def test_registration_and_tool_envelopes():
    ctx = FakeContext()
    plugin.register(ctx)
    assert set(ctx.tools) == {"jev_judge", "jev_gate"}
    assert set(ctx.hooks) == {"pre_tool_call"}
    path, description = ctx.skills["jev-use"]
    assert path.is_file() and f"description: {description}" in path.read_text(encoding="utf-8")
    with patch.dict(os.environ, {"JEV_BACKEND": "mock"}, clear=True):
        outer = json.loads(ctx.tools["jev_judge"]({"state": {}, "questions": [check("Done?")]}))
        assert outer["success"] and outer["error"] is None
        assert json.loads(outer["output"])["backend"] == "mock"
        result = json.loads(ctx.tools["jev_gate"]({"action": {"tool": "terminal", "input": "echo ok"}}))
        assert result["success"] and json.loads(result["output"])["decision"] in {"allow", "deny"}
        malformed = json.loads(ctx.tools["jev_gate"]({"action": {"tool": "terminal"}}))
        assert not malformed["success"] and malformed["error"]
    ctx = FakeContext(fail_tool=True)
    plugin.register(ctx)
    assert set(ctx.tools) == {"jev_gate"} and ctx.hooks and ctx.skills


def test_hook_fast_path_and_block_payload():
    ctx = FakeContext()
    plugin.register(ctx)
    hook = ctx.hooks["pre_tool_call"]
    with patch.object(plugin, "_bounded_gate", return_value={"decision": "deny"}) as review:
        assert hook(tool_name="terminal", args={"command": "touch scratch.txt"}) is None  # off
        ctx.enabled = True
        assert hook(tool_name="read_file", args={"command": "touch scratch.txt"}) is None
        assert hook(tool_name="terminal", args={"command": []}) is None
        assert hook(tool_name="terminal", args={"command": "ls -la"}) is None
        assert hook(tool_name="terminal", args={"command": "git status --short"}) is None
        assert not review.called
        for command in ("echo hi > output.txt", "touch scratch.txt", "find . -delete",
                        "rg --pre helper fixture", "git diff --output=output.txt", "pwd; touch x"):
            result = hook(tool_name="terminal", args={"command": command})
            assert result["action"] == "block" and result["message"]
            assert set(result) == {"action", "message"}
            assert review.call_args.args[0]["input"]["command"] == command
    with patch.object(plugin, "_bounded_gate", side_effect=RuntimeError("offline")):
        assert hook(tool_name="terminal", args={"command": "touch scratch.txt"}) is None
    for decision in ("allow", "escalate"):
        with patch.object(plugin, "_bounded_gate", return_value={"decision": decision}):
            assert hook(tool_name="terminal", args={"command": "touch scratch.txt"}) is None
