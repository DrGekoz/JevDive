"""The LLM text composer and the type-text candidate: the LLM writes text, the runner types it."""

from __future__ import annotations

import inspect
import queue
import threading
import time
from types import SimpleNamespace

import pytest

from jevdive import composer
from jevdive.composer import chain_choices, compose, provider_names, resolve_named, set_chain
from jevdive.config import PRESETS, Config
from jevdive.decision import DecisionRunner
from jevdive.decision.models import ModelScores
from jevdive.engine import Engine
from test_decision import FakeDriver, Scripted, picks, state


# -- fakes ---------------------------------------------------------------------


class FakeLLM:
    """The shape composer.make_client() returns: chat.completions.create(**kwargs)."""

    def __init__(self, answer: str = "", error: BaseException | None = None, model: str = "fake-model"):
        self.calls: list[dict] = []
        self._answer = answer
        self._error = error
        self._model = model
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        if self._error is not None:
            raise self._error
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=self._answer))],
            model=self._model,
        )


def sdk_error(kind: str):
    """A real OpenAI SDK failure, so the classification under test is the real one."""
    import openai

    transport = __import__("httpx2")  # the SDK's own HTTP layer (openai 3.x)
    request = transport.Request("POST", "https://api.openai.com/v1/chat/completions")
    if kind == "timeout":
        return openai.APITimeoutError(request=request)
    response = transport.Response(429, request=request)
    return openai.RateLimitError("rate limited", response=response, body=None)


class TypingDriver(FakeDriver):
    """FakeDriver plus the driver's advertised type_text tool."""

    tools = {"type_text": {}}

    def call(self, name, arguments=None, timeout=60.0):
        if name == "type_text":
            self.calls.append((name, dict(arguments or {})))
            return {"effect": "sent"}
        return super().call(name, arguments, timeout)

    @property
    def typed(self) -> list[dict]:
        return [args for name, args in self.calls if name == "type_text"]


SUBJECT_ID = "type:ax:text_input:subject"


def typing_states(typed_value: str = "Polite subject line") -> TypingDriver:
    before = state("s00000001", [("Edit", "Subject"), ("Button", "Send")])
    after = state("s00000002", [("Edit", "Subject"), ("Button", "Send")])
    before["elements"][0]["value"] = ""
    after["elements"][0]["value"] = typed_value
    return TypingDriver(before, after)


# -- the chain order -----------------------------------------------------------


def test_the_chain_puts_the_active_provider_first_then_llm_chain_in_order():
    cfg = Config(provider="openai", llm_chain="Anthropic, MAGNITUDE, openai, anthropic")
    assert provider_names(cfg) == ["openai", "anthropic", "magnitude"]


def test_a_chain_entry_remembers_the_model_added_from_its_provider_page():
    from jevdive.composer import chain_entries

    cfg = Config(provider="magnitude", model="hf:qvac", llm_chain="openai=gpt-5,anthropic")
    entries = chain_entries(cfg)
    assert [(e.provider, e.model) for e in entries] == [("magnitude", "hf:qvac"), ("openai", "gpt-5"), ("anthropic", "")]
    assert set_chain(cfg, ["openai=gpt-5", "anthropic"]) == ["magnitude", "openai", "anthropic"]
    assert cfg.llm_chain == "openai=gpt-5,anthropic"
    assert provider_names(cfg) == ["magnitude", "openai", "anthropic"]  # names unchanged for every other caller


def test_set_chain_keeps_the_active_provider_first_and_refuses_unknown_names():
    cfg = Config(provider="openai", model="m")
    assert set_chain(cfg, ["anthropic", "openai", "gemini", "anthropic"]) == ["openai", "anthropic", "gemini"]
    assert cfg.llm_chain == "anthropic,gemini"
    with pytest.raises(ValueError, match="unknown LLM provider"):
        set_chain(cfg, ["telepathy"])
    assert cfg.llm_chain == "anthropic,gemini"  # a refused chain leaves the old one alone


def test_a_custom_active_provider_is_a_chain_name_of_its_own():
    cfg = Config(provider="myproxy", base_url="https://proxy.invalid/v1", model="m")
    assert "myproxy" in chain_choices(cfg) and "openai" in chain_choices(cfg)
    assert set_chain(cfg, ["myproxy", "groq"]) == ["myproxy", "groq"]
    assert cfg.llm_chain == "groq"


def test_the_llm_chain_command_saves_the_order_and_status_reads_it_back():
    from test_engine import Shell

    shell = Shell(cfg=Config(provider="openai", model="m", api_key="sk-test"))
    shell.send(type="llm.chain.set", id=1, providers="anthropic,magnitude")
    result = shell.reply_to(1)["result"]
    assert result["chain"] == ["openai", "anthropic", "magnitude"]
    assert result["active"] == "openai" and "openai" in result["choices"]
    assert shell.engine.cfg.llm_chain == "anthropic,magnitude"
    assert shell.saved, "the chain must be saved to config.json"

    shell.send(type="llm.status", id=2)
    assert shell.reply_to(2)["result"]["chain"] == ["openai", "anthropic", "magnitude"]

    shell.send(type="llm.chain.set", id=3, providers="telepathy")
    assert "unknown LLM provider" in shell.reply_to(3)["error"]


# -- compose -------------------------------------------------------------------


def test_compose_asks_the_active_provider_for_text_only_and_cleans_a_fence(monkeypatch):
    seen: list[str] = []
    fake = FakeLLM("```\nPolite subject line\n```", model="gpt-4.1-2025")
    monkeypatch.setattr(composer, "make_client", lambda cfg, provider, *_: (seen.append(provider), (fake, "gpt-4.1"))[1])

    cfg = Config(provider="openai", model="gpt-4.1")
    result = compose(cfg, "write a short polite email subject", context="type-text: failed")
    assert seen == ["openai"]
    assert result["text"] == "Polite subject line"
    assert result["provider"] == "openai" and result["model"] == "gpt-4.1-2025"
    assert result["switches"] == [] and result["ms"] >= 0
    sent = fake.calls[0]
    assert sent["messages"][0]["role"] == "system" and "no explanation" in sent["messages"][0]["content"]
    assert sent["messages"][-1] == {"role": "user", "content": "write a short polite email subject"}
    assert any("Context (do not repeat it): type-text: failed" in m["content"] for m in sent["messages"])


def test_the_magnitude_provider_composes_with_reasoning_turned_off(monkeypatch):
    fake = FakeLLM("Delayed Invoice Update")
    monkeypatch.setattr(composer, "make_client", lambda cfg, provider, *_: (fake, "hf:org/qwen.gguf"))
    compose(Config(provider="magnitude", model="hf:org/qwen.gguf"), "write a subject")
    assert fake.calls[0]["extra_body"] == {"reasoning": {"enabled": False}}
    other = FakeLLM("Subject")
    monkeypatch.setattr(composer, "make_client", lambda cfg, provider, *_: (other, "gpt-4.1"))
    compose(Config(provider="openai", model="gpt-4.1"), "write a subject")
    assert "extra_body" not in other.calls[0]  # a cloud provider's own defaults are left alone


def test_resolve_named_reads_a_preset_and_refuses_an_unconfigured_custom_provider():
    cfg = Config(provider="openai", model="gpt-4.1")
    base, model, _ = resolve_named(cfg, "anthropic")
    assert base == PRESETS["anthropic"][0] and model == PRESETS["anthropic"][1]
    with pytest.raises(ValueError, match="not set up"):
        resolve_named(cfg, "some-other-endpoint")


def test_resolve_named_uses_the_config_key_for_the_active_provider_only(monkeypatch):
    for name in ("JEVDIVE_API_KEY", "GROQ_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("jevdive.secrets.get_key", lambda name: None)
    cfg = Config(provider="openai", base_url="https://proxy.invalid/v1", model="m", api_key="sk-active")
    assert resolve_named(cfg, "openai") == ("https://proxy.invalid/v1", "m", "sk-active")
    assert resolve_named(cfg, "groq")[2] == "not-needed"  # another provider never borrows the active key


def test_a_provider_failure_moves_to_the_next_llm_in_the_chain(monkeypatch):
    for kind, reason in (("timeout", "timeout"), ("rate_limit", "rate_limit")):
        failing = FakeLLM(error=sdk_error(kind))
        working = FakeLLM("Polite subject line")
        clients = {"openai": (failing, "gpt-4.1"), "anthropic": (working, "claude-sonnet-5-5")}
        monkeypatch.setattr(composer, "make_client", lambda cfg, provider, model="", _c=clients: _c[provider])

        cfg = Config(provider="openai", model="gpt-4.1", llm_chain="anthropic")
        switches = []
        result = compose(cfg, "write a polite subject", on_switch=switches.append)
        assert result["provider"] == "anthropic" and result["text"] == "Polite subject line"
        assert len(switches) == 1
        assert (switches[0].from_provider, switches[0].to_provider, switches[0].reason) == ("openai", "anthropic", reason)
        assert [s["to"] for s in result["switches"]] == ["anthropic"]


def test_every_llm_failing_raises_the_last_providers_error(monkeypatch):
    clients = {
        "openai": (FakeLLM(error=sdk_error("rate_limit")), "gpt-4.1"),
        "anthropic": (FakeLLM(error=ConnectionError("anthropic is down")), "claude-sonnet-5-5"),
    }
    monkeypatch.setattr(composer, "make_client", lambda cfg, provider, *_: clients[provider])
    cfg = Config(provider="openai", model="gpt-4.1", llm_chain="anthropic")
    with pytest.raises(ConnectionError, match="anthropic is down"):
        compose(cfg, "write a polite subject")


def test_an_empty_answer_is_a_failure_not_a_blank_typing():
    fake = FakeLLM("   ")
    import jevdive.composer as module

    original = module.make_client
    module.make_client = lambda cfg, provider, *_: (fake, "gpt-4.1")
    try:
        with pytest.raises(ValueError, match="returned no text"):
            compose(Config(provider="openai", model="gpt-4.1"), "write a polite subject")
    finally:
        module.make_client = original


def test_the_sdk_errors_classify_into_the_chains_reasons():
    from jevdive.decision.fallback import classify

    assert classify(composer.classified(sdk_error("timeout"))) == "timeout"
    assert classify(composer.classified(sdk_error("rate_limit"))) == "rate_limit"
    assert classify(composer.classified(ConnectionError("down"))) == "transport"
    assert classify(composer.classified(ValueError("the LLM returned no text"))) == "malformed"
    plain = ValueError("something else entirely")
    assert composer.classified(plain) is plain  # an unknown error is passed through untouched


# -- the composer cannot act ---------------------------------------------------


def test_the_composer_never_reaches_the_driver():
    source = inspect.getsource(composer)
    for forbidden in ("type_text", "ToolBox", "decision.driver", "Driver(", "safety", "actions"):
        assert forbidden not in source

    from jevdive.decision import runner as runner_module

    assert "type_text" in inspect.getsource(runner_module)  # the runner is what types


def test_compose_returns_text_and_nothing_the_driver_could_use(monkeypatch):
    monkeypatch.setattr(composer, "make_client", lambda cfg, provider, *_: (FakeLLM("Hello"), "m"))
    result = compose(Config(provider="openai", model="m"), "say hello")
    assert set(result) == {"text", "provider", "model", "ms", "switches"}


def test_without_a_composer_the_candidate_table_has_no_type_text():
    driver = FakeDriver(state("s00000001", [("Button", "Seven")]))
    runner = DecisionRunner(driver, Scripted(picks("ax:button:seven")))
    observation = runner.observe(10, 20)
    assert "type-text" not in [c.id for c in runner.candidates(observation, 20, "press Seven")]
    assert "type-text" in [c.id for c in DecisionRunner(driver, Scripted(picks("ax:button:seven")), compose=lambda g, h: "x").candidates(observation, 20, "press Seven")]


# -- the runner types the composed text ---------------------------------------


def test_the_type_text_candidate_composes_gates_and_types_the_text():
    driver = typing_states()
    reviewed: list[str] = []
    composed: list[tuple[str, list]] = []

    def review(text: str) -> str:
        reviewed.append(text)
        return text

    def write(goal: str, history: list) -> str:
        composed.append((goal, list(history)))
        return "Polite subject line"

    events: list[dict] = []
    runner = DecisionRunner(driver, Scripted(picks(SUBJECT_ID)), on_event=events.append, compose=write, review=review)
    result = runner.run("write a short polite email subject into the subject field", 10, 20)

    assert result.outcome == "verified" and result.steps == 1
    assert composed and composed[0][0] == "write a short polite email subject into the subject field"
    assert reviewed == ["Polite subject line"]  # the Allow gate saw the LLM's text
    assert driver.typed == [{"pid": 10, "window_id": 20, "element_token": "s00000001:0",
                              "text": "Polite subject line", "delivery_mode": "background", "literal": True}]
    assert driver.clicks == []
    phases = [e["phase"] for e in events if e["type"] == "decision"]
    assert phases == ["decided", "acting", "verified"]
    assert result.history == [{"selected_id": SUBJECT_ID, "outcome": "verified"}]


def test_the_edited_text_is_what_gets_typed():
    driver = typing_states("Edited subject")
    seen: list[str] = []
    runner = DecisionRunner(
        driver,
        Scripted(picks(SUBJECT_ID)),
        compose=lambda goal, history: "Draft subject",
        review=lambda text: (seen.append(text), "Edited subject")[1],
    )
    result = runner.run("write a polite subject", 10, 20)
    assert result.outcome == "verified"
    assert seen == ["Draft subject"]
    assert [t["text"] for t in driver.typed] == ["Edited subject"]


def test_denying_the_gate_types_nothing():
    driver = typing_states()
    events: list[dict] = []
    runner = DecisionRunner(
        driver,
        Scripted(picks(SUBJECT_ID)),
        on_event=events.append,
        compose=lambda goal, history: "Draft subject",
        review=lambda text: None,
    )
    result = runner.run("write a polite subject", 10, 20)
    assert result.outcome == "denied" and driver.typed == []
    assert "denied" in [e["phase"] for e in events if e["type"] == "decision"]


def test_a_failed_composition_is_reported_and_the_loop_carries_on():
    before = state("s00000001", [("Text", "Display is 0"), ("Button", "Seven")])
    middle = state("s00000002", [("Text", "Display is 0"), ("Button", "Seven")])
    after = state("s00000003", [("Text", "Display is 7"), ("Button", "Seven")])
    driver = FakeDriver(before, middle, after)
    events: list[dict] = []

    def boom(goal: str, history: list) -> str:
        raise ValueError("the LLM returned no text")

    runner = DecisionRunner(
        driver,
        Scripted(picks("type-text"), picks("ax:button:seven")),
        on_event=events.append,
        compose=boom,
    )
    result = runner.run("write a polite subject", 10, 20)
    assert result.outcome == "verified" and len(driver.clicks) == 1
    assert "compose_failed" in [e["phase"] for e in events if e["type"] == "decision"]
    assert result.history[0] == {"selected_id": "type-text", "outcome": "failed"}


# -- the engine: compose_text and the editable Allow gate ---------------------


def engine(events: queue.Queue) -> Engine:
    return Engine(Config(provider="openai", model="gpt-4.1", api_key="sk-test", llm_chain="anthropic"),
                  events.put, lambda e: None, save=lambda cfg: None)


def test_engine_compose_text_reports_an_llm_switch(monkeypatch):
    clients = {
        "openai": (FakeLLM(error=sdk_error("rate_limit")), "gpt-4.1"),
        "anthropic": (FakeLLM("Polite subject line"), "claude-sonnet-5-5"),
    }
    monkeypatch.setattr(composer, "make_client", lambda cfg, provider, *_: clients[provider])
    events: queue.Queue = queue.Queue()
    assert engine(events).compose_text("write a polite subject", []) == "Polite subject line"
    switched = None
    while not events.empty():
        event = events.get_nowait()
        if event.get("phase") == "llm_switched":
            switched = event
    assert switched and switched["from"] == "openai" and switched["to"] == "anthropic" and switched["reason"] == "rate_limit"


def test_the_allow_gate_shows_an_editable_draft_and_returns_the_edit():
    events: queue.Queue = queue.Queue()
    shell_engine = engine(events)
    answer: dict = {}

    def ask() -> None:
        answer["text"] = shell_engine.ask_text("Draft subject")

    thread = threading.Thread(target=ask)
    thread.start()
    confirm = None
    deadline = time.time() + 5
    while time.time() < deadline and confirm is None:
        try:
            event = events.get(timeout=0.2)
        except queue.Empty:
            continue
        if event["type"] == "confirm":
            confirm = event
    assert confirm is not None
    assert confirm["editable"] is True and confirm["draft"] == "Draft subject"

    shell_engine.confirm_answer({"ok": True, "text": "Edited subject"})
    thread.join(5)
    assert answer.get("text") == "Edited subject"


def test_the_gate_returns_the_draft_when_approved_unchanged_and_none_when_denied():
    # Clearing the review box returns ""; the runner must not re-insert the draft.
    for reply, expected in (({"ok": True}, "Draft subject"), ({"ok": False}, None), ({"ok": True, "text": ""}, "")):
        events: queue.Queue = queue.Queue()
        shell_engine = engine(events)
        answer: dict = {}
        thread = threading.Thread(target=lambda e=shell_engine, a=answer: a.setdefault("text", e.ask_text("Draft subject")))
        thread.start()
        event = events.get(timeout=5)
        while event["type"] != "confirm":
            event = events.get(timeout=5)
        shell_engine.confirm_answer(reply)
        thread.join(5)
        assert answer.get("text") == expected


def test_a_type_text_model_answer_that_is_too_thin_stays_on_the_provider():
    # the type-text candidate needs the same score and margin as any other candidate
    driver = typing_states()
    weak = {SUBJECT_ID: 0.5, "reobserve": 0.3, "abstain": 0.2}
    model = Scripted(lambda request: ModelScores({c["id"]: weak.get(c["id"], 0.0) for c in request.candidates}, "m"))
    runner = DecisionRunner(driver, model, max_steps=1, compose=lambda goal, history: "Draft", review=lambda text: text)
    result = runner.run("write a polite subject", 10, 20)
    assert result.outcome == "max_steps" and driver.typed == []
