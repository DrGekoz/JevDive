"""Decision providers: Drex, TypeSafe, and the fallback chain that wraps them."""

from __future__ import annotations

import json
import socket
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from jevdive.decision import DecisionRunner, MockDecisionModel, validate_request
from jevdive.decision.drex import (
    DrexConfig,
    DrexDecisionModel,
    drex_payload,
    image_data_url,
    read_drex_config,
    validate_drex_config,
)
from jevdive.decision.fallback import FallbackChain, classify
from jevdive.decision.models import DecisionRequest, ModelScores, OptionLimitError
from jevdive.decision.openjev import OpenJevError, systemone_url
from jevdive.decision.providers import build_decision_model, build_provider, provider_names
from jevdive.decision.typesafe import TypeSafeDecisionModel
from jevdive.config import Config

from test_decision import FakeDriver, Scripted, picks, state


def request_v1() -> DecisionRequest:
    validated = validate_request(
        {
            "schema": "cua.jev_choice_request_v1",
            "goal": "Press the Seven button",
            "capture_id": "cap-1",
            "regions": [],
            "history": [],
            "candidates": [
                {"id": "ax:button:seven", "description": "Press button “Seven”"},
                {"id": "reobserve", "description": "Look again."},
                {"id": "abstain", "description": "Stop."},
            ],
        }
    )
    return DecisionRequest.from_validated(validated)


GOOD_ANSWERS = {
    "answers": {
        "candidate": {
            "type": "choice",
            "choice": "ax:button:seven",
            "confidence": 0.9,
            "probabilities": {"ax:button:seven": 0.9, "reobserve": 0.07, "abstain": 0.03},
        }
    },
    "model": "drex-max",
}


# -- Drex ----------------------------------------------------------------------


def test_drex_config_reads_nace_key_and_defaults():
    config = read_drex_config({"NACE_API_KEY": " k ", "DREX_TIMEOUT_MS": "5000"})
    assert config.api_key == "k" and config.model == "drex-max"
    assert config.base_url == "https://console.nace.ai" and config.timeout_ms == 5000


def test_drex_needs_a_key_and_https():
    with pytest.raises(OpenJevError) as missing:
        validate_drex_config(DrexConfig(api_key=""))
    assert missing.value.code == "missing_base_url" and "NACE_API_KEY" in str(missing.value)
    with pytest.raises(OpenJevError) as insecure:
        validate_drex_config(DrexConfig(api_key="k", base_url="http://console.nace.ai"))
    assert insecure.value.code == "insecure_credentials"
    assert validate_drex_config(DrexConfig(api_key="k")) == "https://console.nace.ai/v1/systemone"


def test_drex_payload_sends_the_observation_as_text_and_one_choice_question():
    request = request_v1()
    payload = drex_payload(request, "drex-max")
    assert payload["model"] == "drex-max"
    assert payload["state"]["observation"] == json.dumps(request.provider_observation(), separators=(",", ":"), ensure_ascii=False)
    assert payload["questions"]["candidate"] == {"type": "choice", "instructions": request.goal, "criteria": request.criteria}
    assert "images" not in payload


def test_drex_payload_carries_a_screenshot_only_when_given_one():
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 8
    assert image_data_url(png).startswith("data:image/png;base64,")
    assert image_data_url(b"\xff\xd8\xff\xe0rest").startswith("data:image/jpeg;base64,")
    with pytest.raises(ValueError):
        image_data_url(b"GIF89a")
    payload = drex_payload(request_v1(), "drex-max", (image_data_url(png),))
    assert payload["images"] == [image_data_url(png)]


def test_drex_score_posts_to_system_one_and_parses_the_choice():
    seen = {}

    def transport(url, body, headers, timeout):
        seen.update(url=url, body=json.loads(body), headers=headers, timeout=timeout)
        return GOOD_ANSWERS

    model = DrexDecisionModel(DrexConfig(api_key="secret", timeout_ms=2500), transport=transport)
    scores = model.score(request_v1())
    assert seen["url"] == systemone_url("https://console.nace.ai") == "https://console.nace.ai/v1/systemone"
    assert seen["headers"]["Authorization"] == "Bearer secret" and seen["timeout"] == 2.5
    assert scores.selected_id == "ax:button:seven" and scores.confidence == 0.9
    assert scores.probabilities["ax:button:seven"] == 0.9 and scores.model == "drex-max"


def test_drex_score_sends_the_screenshot_in_images():
    seen = {}

    def transport(url, body, headers, timeout):
        seen["body"] = json.loads(body)
        return GOOD_ANSWERS

    png = b"\x89PNG\r\n\x1a\n" + b"0" * 8
    DrexDecisionModel(DrexConfig(api_key="k"), transport=transport, screenshot=png).score(request_v1())
    assert seen["body"]["images"] == [image_data_url(png)]


@pytest.mark.parametrize(
    "response",
    [
        {},
        {"answers": {}},
        {"answers": {"candidate": {"type": "text"}}},
        {"answers": {"candidate": {"type": "choice", "choice": 7, "confidence": 0.5, "probabilities": {}}}},
        {"answers": {"candidate": {"type": "choice", "choice": "x", "confidence": 2.0, "probabilities": {}}}},
        {"answers": {"candidate": {"type": "choice", "choice": "x", "confidence": 0.5}}},
    ],
)
def test_drex_rejects_a_malformed_answer(response):
    model = DrexDecisionModel(DrexConfig(api_key="k"), transport=lambda *a: response)
    with pytest.raises(OpenJevError) as caught:
        model.score(request_v1())
    assert caught.value.code == "invalid_response"


# -- TypeSafe ------------------------------------------------------------------


class FakeTypeSafeClient:
    def __init__(self, answer=None, error=None):
        self.answer = answer
        self.error = error
        self.calls = []

    def system_one(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.answer


def typesafe_answer(choice="ax:button:seven", confidence=0.9, probabilities=None, model="jev-1"):
    probabilities = probabilities if probabilities is not None else {"ax:button:seven": 0.9, "reobserve": 0.07, "abstain": 0.03}
    return SimpleNamespace(
        choices={"candidate": SimpleNamespace(choice=choice, confidence=confidence, probabilities=probabilities)},
        model=model,
    )


def test_typesafe_sends_the_observation_and_a_choice_question(monkeypatch):
    import sys
    import types

    fake_sdk = types.ModuleType("typesafe_sdk")
    fake_sdk.Choice = lambda instructions, criteria: {"instructions": instructions, "criteria": criteria}
    monkeypatch.setitem(sys.modules, "typesafe_sdk", fake_sdk)
    client = FakeTypeSafeClient(answer=typesafe_answer())
    request = request_v1()
    scores = TypeSafeDecisionModel(client).score(request)
    call = client.calls[0]
    assert call["state"]["observation"] == json.dumps(request.provider_observation(), separators=(",", ":"), ensure_ascii=False)
    assert call["questions"]["candidate"]["instructions"] == request.goal
    assert call["questions"]["candidate"]["criteria"] == request.criteria
    assert scores.selected_id == "ax:button:seven" and scores.model == "jev-1" and scores.confidence == 0.9


def test_typesafe_sends_the_screenshot_under_the_images_header(monkeypatch):
    import sys
    import types
    from dataclasses import replace

    fake_sdk = types.ModuleType("typesafe_sdk")
    fake_sdk.Choice = lambda instructions, criteria: {"instructions": instructions, "criteria": criteria}
    fake_sdk.Image = lambda data: {"image": data}
    monkeypatch.setitem(sys.modules, "typesafe_sdk", fake_sdk)
    client = FakeTypeSafeClient(answer=typesafe_answer())
    png = b"\x89PNG\r\n\x1a\n screenshot"
    TypeSafeDecisionModel(client).score(replace(request_v1(), screenshot=png))
    call = client.calls[0]
    assert call["state"]["screen"] == {"image": png}
    assert call["extra_headers"] == {"TypeSafe-Danger-Zone-Images": "true"}


def test_typesafe_without_a_screenshot_sends_no_image_header(monkeypatch):
    import sys
    import types

    fake_sdk = types.ModuleType("typesafe_sdk")
    fake_sdk.Choice = lambda instructions, criteria: {"instructions": instructions, "criteria": criteria}
    monkeypatch.setitem(sys.modules, "typesafe_sdk", fake_sdk)
    client = FakeTypeSafeClient(answer=typesafe_answer())
    TypeSafeDecisionModel(client).score(request_v1())
    assert "screen" not in client.calls[0]["state"] and "extra_headers" not in client.calls[0]


def test_typesafe_reads_the_key_saved_in_the_credential_store(monkeypatch):
    import sys
    import types

    from jevdive import secrets

    seen: dict = {}

    class FakeClient:
        def __init__(self, **kwargs):
            seen.update(kwargs)

        def system_one(self, **kwargs):
            return typesafe_answer()

    fake_sdk = types.ModuleType("typesafe_sdk")
    fake_sdk.Choice = lambda instructions, criteria: {"instructions": instructions, "criteria": criteria}
    fake_sdk.TypeSafeClient = FakeClient
    monkeypatch.setitem(sys.modules, "typesafe_sdk", fake_sdk)
    monkeypatch.setattr(secrets, "get_key", lambda name: "ts-stored-key" if name == "typesafe" else None)
    TypeSafeDecisionModel().score(request_v1())
    assert seen["api_key"] == "ts-stored-key"


def test_typesafe_sends_the_screenshot_under_the_images_header(monkeypatch):
    import sys
    import types
    from dataclasses import replace

    fake_sdk = types.ModuleType("typesafe_sdk")
    fake_sdk.Choice = lambda instructions, criteria: {"instructions": instructions, "criteria": criteria}
    fake_sdk.Image = lambda data: {"image": data}
    monkeypatch.setitem(sys.modules, "typesafe_sdk", fake_sdk)
    client = FakeTypeSafeClient(answer=typesafe_answer())
    png = b"\x89PNG\r\n\x1a\n screenshot"
    TypeSafeDecisionModel(client).score(replace(request_v1(), screenshot=png))
    call = client.calls[0]
    assert call["state"]["screen"] == {"image": png}
    assert call["extra_headers"] == {"TypeSafe-Danger-Zone-Images": "true"}


def test_typesafe_without_a_screenshot_sends_no_image_header(monkeypatch):
    import sys
    import types

    fake_sdk = types.ModuleType("typesafe_sdk")
    fake_sdk.Choice = lambda instructions, criteria: {"instructions": instructions, "criteria": criteria}
    monkeypatch.setitem(sys.modules, "typesafe_sdk", fake_sdk)
    client = FakeTypeSafeClient(answer=typesafe_answer())
    TypeSafeDecisionModel(client).score(request_v1())
    assert "screen" not in client.calls[0]["state"] and "extra_headers" not in client.calls[0]


def test_typesafe_reads_the_key_saved_in_the_credential_store(monkeypatch):
    import sys
    import types

    from jevdive import secrets

    seen: dict = {}

    class FakeClient:
        def __init__(self, **kwargs):
            seen.update(kwargs)

        def system_one(self, **kwargs):
            return typesafe_answer()

    fake_sdk = types.ModuleType("typesafe_sdk")
    fake_sdk.Choice = lambda instructions, criteria: {"instructions": instructions, "criteria": criteria}
    fake_sdk.TypeSafeClient = FakeClient
    monkeypatch.setitem(sys.modules, "typesafe_sdk", fake_sdk)
    monkeypatch.setattr(secrets, "get_key", lambda name: "ts-stored-key" if name == "typesafe" else None)
    TypeSafeDecisionModel().score(request_v1())
    assert seen["api_key"] == "ts-stored-key"


def test_typesafe_without_the_sdk_is_a_setup_failure(monkeypatch):
    import sys

    monkeypatch.setitem(sys.modules, "typesafe_sdk", None)  # import raises ImportError
    with pytest.raises(OpenJevError) as caught:
        TypeSafeDecisionModel().score(request_v1())
    assert classify(caught.value) == "setup"


def test_typesafe_rejects_a_malformed_answer(monkeypatch):
    import sys
    import types

    fake_sdk = types.ModuleType("typesafe_sdk")
    fake_sdk.Choice = lambda instructions, criteria: {"instructions": instructions, "criteria": criteria}
    monkeypatch.setitem(sys.modules, "typesafe_sdk", fake_sdk)
    for bad in (
        SimpleNamespace(choices={}),
        typesafe_answer(choice=None),
        typesafe_answer(confidence=float("nan")),
        typesafe_answer(probabilities={"ax:button:seven": 3.0}),
        SimpleNamespace(choices={"candidate": SimpleNamespace(choice="a", confidence=0.5)}),
    ):
        with pytest.raises(OpenJevError) as caught:
            TypeSafeDecisionModel(FakeTypeSafeClient(answer=bad)).score(request_v1())
        assert caught.value.code == "invalid_response"


# -- failure classification ----------------------------------------------------


@pytest.mark.parametrize(
    "error, reason",
    [
        (OpenJevError("timeout", "OpenJev request timed out"), "timeout"),
        (OpenJevError("http_error", "OpenJev endpoint returned HTTP 402"), "quota"),
        (OpenJevError("http_error", "OpenJev endpoint returned HTTP 429"), "rate_limit"),
        (OpenJevError("http_error", "OpenJev endpoint returned HTTP 503"), "transport"),
        (OpenJevError("http_error", "OpenJev endpoint is unreachable"), "transport"),
        (OpenJevError("http_error", "OpenJev endpoint returned HTTP 401"), "setup"),
        (OpenJevError("http_error", "OpenJev endpoint returned HTTP 403: quota exhausted"), "quota"),
        (OpenJevError("invalid_response", "OpenJev response is not JSON"), "malformed"),
        (OpenJevError("response_too_large", "too big"), "malformed"),
        (OpenJevError("missing_base_url", "OPENJEV_BASE_URL is not set"), "setup"),
        (OpenJevError("invalid_url", "bad url"), "setup"),
        (OpenJevError("insecure_credentials", "key over http"), "setup"),
        (TimeoutError("slow"), "timeout"),
        (socket.timeout("slow"), "timeout"),
        (ConnectionResetError("reset"), "transport"),
        (ValueError("NACE_API_KEY is not set"), "setup"),
        (ValueError("the model answered nonsense"), "malformed"),
        (KeyError("answers"), "malformed"),
        (OptionLimitError("too many"), None),
        (RuntimeError("something else entirely"), None),
    ],
)
def test_classify_maps_failures_to_reasons(error, reason):
    assert classify(error) == reason


def test_classify_treats_gpu_and_engine_errors_as_setup():
    class GpuError(RuntimeError):
        pass

    class MagnitudeError(RuntimeError):
        pass

    assert classify(GpuError("no NVIDIA GPU")) == "setup"
    assert classify(MagnitudeError("engine not installed")) == "setup"


# -- the fallback chain --------------------------------------------------------


class Flaky:
    def __init__(self, name, error=None, scores=None):
        self.name = name
        self.error = error
        self.scores = scores
        self.calls = 0
        self.requests = []

    def score(self, request):
        self.calls += 1
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        if callable(self.scores):
            return self.scores(request)
        return self.scores


def scores_for(request, top="ax:button:seven", confidence=0.9):
    return ModelScores(
        {c["id"]: (confidence if c["id"] == top else (1.0 - confidence) / max(1, len(request.candidates) - 1)) for c in request.candidates},
        "flaky",
        selected_id=top,
        confidence=confidence,
    )


@pytest.mark.parametrize(
    "error, reason",
    [
        (OpenJevError("timeout", "timed out"), "timeout"),
        (OpenJevError("http_error", "HTTP 402"), "quota"),
        (OpenJevError("http_error", "HTTP 429"), "rate_limit"),
        (OpenJevError("http_error", "HTTP 500"), "transport"),
        (ConnectionError("down"), "transport"),
        (OpenJevError("invalid_response", "not JSON"), "malformed"),
        (OpenJevError("missing_base_url", "X is not set"), "setup"),
        (ValueError("bad scores"), "malformed"),
    ],
)
def test_every_failure_class_advances_the_chain(error, reason):
    seen = []
    first = Flaky("first", error=error)
    second = Flaky("second", scores=scores_for)
    chain = FallbackChain([first, second], on_switch=seen.append, clock=lambda: 1234.5)
    scores = chain.score(request_v1())
    assert scores.selected_id == "ax:button:seven" and chain.active_name == "second"
    assert [s.reason for s in seen] == [reason] and seen[0].from_provider == "first" and seen[0].to_provider == "second"
    assert seen[0].at == 1234.5 and seen[0].to_wire()["reason"] == reason and seen[0].to_wire()["at"].startswith("1970-01-01")
    assert chain.switches == seen


@pytest.mark.parametrize("top", ["abstain", "reobserve"])
def test_abstain_and_reobserve_are_valid_answers_and_stay_on_the_provider(top):
    first = Flaky("first", scores=lambda request: scores_for(request, top=top, confidence=0.8))
    second = Flaky("second", scores=scores_for)
    chain = FallbackChain([first, second])
    assert chain.score(request_v1()).selected_id == top
    assert chain.active_name == "first" and chain.switches == [] and second.calls == 0


def test_a_low_confidence_answer_does_not_switch_provider():
    first = Flaky("first", scores=lambda request: scores_for(request, confidence=0.4))
    second = Flaky("second", scores=scores_for)
    chain = FallbackChain([first, second])
    chain.score(request_v1())
    assert chain.active_name == "first" and chain.switches == []


def test_a_malformed_score_advances_the_chain():
    first = Flaky("first", scores=ModelScores({"ax:button:seven": 0.5}, "flaky"))  # wrong candidate set
    second = Flaky("second", scores=scores_for)
    chain = FallbackChain([first, second])
    assert chain.score(request_v1()).selected_id == "ax:button:seven"
    assert [s.reason for s in chain.switches] == ["malformed"] and chain.active_name == "second"


def test_a_non_provider_error_is_not_failed_over():
    first = Flaky("first", error=RuntimeError("a bug"))
    second = Flaky("second", scores=scores_for)
    with pytest.raises(RuntimeError):
        FallbackChain([first, second]).score(request_v1())
    assert second.calls == 0


def test_option_limit_is_the_callers_problem_and_stays():
    first = Flaky("first", error=OptionLimitError("too many candidates"))
    second = Flaky("second", scores=scores_for)
    chain = FallbackChain([first, second])
    with pytest.raises(OptionLimitError):
        chain.score(request_v1())
    assert chain.switches == [] and second.calls == 0


def test_the_last_provider_s_error_is_raised():
    first = Flaky("first", error=OpenJevError("timeout", "timed out"))
    second = Flaky("second", error=OpenJevError("http_error", "HTTP 503"))
    chain = FallbackChain([first, second])
    with pytest.raises(OpenJevError):
        chain.score(request_v1())
    assert [s.reason for s in chain.switches] == ["timeout"]


def test_a_chain_needs_at_least_one_provider():
    with pytest.raises(ValueError):
        FallbackChain([])


# -- through the runner: a mid-task switch keeps the goal and history ----------


def test_mid_task_switch_continues_the_same_goal_with_its_history():
    first = Flaky("first", error=OpenJevError("timeout", "timed out"))
    second = Scripted(picks("ax:button:seven"))
    chain = FallbackChain([first, second])
    driver = FakeDriver(
        state("s00000001", [("Text", "Display is 0"), ("Button", "Seven"), ("Button", "Eight")]),
        state("s00000002", [("Text", "Display is 7"), ("Button", "Seven"), ("Button", "Eight")]),
    )
    events = []
    result = DecisionRunner(driver, chain, on_event=events.append).run("Press the Seven button", 10, 20)
    assert result.outcome == "verified" and result.steps == 1
    assert chain.active_name == "scripted" and [s.reason for s in chain.switches] == ["timeout"]
    assert second.requests[0].goal == "Press the Seven button"


def test_a_switch_in_the_middle_of_a_task_keeps_earlier_history():
    # step 1: the first provider reobserves; step 2: it times out; the second provider sees that history
    class FirstProvider:
        name = "first"

        def __init__(self):
            self.calls = 0

        def score(self, request):
            self.calls += 1
            if self.calls == 1:
                return scores_for(request, top="reobserve", confidence=0.8)
            raise OpenJevError("timeout", "timed out")

    second = Scripted(picks("ax:button:seven"))
    chain = FallbackChain([FirstProvider(), second])
    driver = FakeDriver(
        state("s00000001", [("Text", "Display is 0"), ("Button", "Seven")]),
        state("s00000002", [("Text", "Display is 0"), ("Button", "Seven")]),
        state("s00000003", [("Text", "Display is 7"), ("Button", "Seven")]),
    )
    result = DecisionRunner(driver, chain, on_event=lambda e: None).run("Press Seven", 10, 20)
    assert result.outcome == "verified" and result.steps == 2
    assert chain.switches and chain.switches[0].reason == "timeout"
    # the second provider's request carries the history of the first step
    seen_history = second.requests[0].history
    assert seen_history and seen_history[-1]["outcome"] == "reobserve"
    assert second.requests[0].goal == "Press Seven"


def scores_for_for(top):
    return lambda request: scores_for(request, top=top, confidence=0.8)


# -- the provider factory ------------------------------------------------------


def test_provider_names_are_ordered_and_deduplicated():
    cfg = Config(decision_provider="kev", decision_fallback=" drex , openjev, kev, ")
    assert provider_names(cfg) == ["kev", "drex", "openjev"]


def test_build_decision_model_returns_the_single_provider_or_a_chain():
    single = build_decision_model(Config(decision_provider="mock", decision_fallback=""))
    assert isinstance(single, MockDecisionModel)
    chained = build_decision_model(Config(decision_provider="mock", decision_fallback="kev"))
    assert isinstance(chained, FallbackChain) and [type(p).__name__ for p in chained.providers] == ["MockDecisionModel", "OpenJevDecisionModel"]
    default = build_decision_model(Config())  # the default chain is Jev (TypeSafe) alone: no fallback
    assert isinstance(default, TypeSafeDecisionModel) and provider_names(Config()) == ["typesafe"]


def test_the_default_chain_never_falls_back_to_openjev():
    """A Jev failure is reported, not handed to the local OpenJev-compatible endpoint."""
    names = provider_names(Config())
    assert names == ["typesafe"]
    assert "kev" not in names and "openjev" not in names


def test_build_provider_refuses_an_unknown_name():
    with pytest.raises(ValueError):
        build_provider("mystery", Config())


def test_the_kev_provider_follows_the_port_recorded_in_the_config():
    recorded = build_provider("kev", Config(decision_provider="kev", decision_model="kev", kev_port=8123))
    assert recorded.config.base_url == "http://127.0.0.1:8123"
    default = build_provider("kev", Config(decision_provider="kev", decision_model="kev"))
    assert default.config.base_url == "http://127.0.0.1:8010"
    explicit = build_provider("kev", Config(decision_provider="kev", decision_model="kev", kev_port=8123, decision_base_url="http://127.0.0.1:9000"))
    assert explicit.config.base_url == "http://127.0.0.1:9000"  # an explicit URL still wins
