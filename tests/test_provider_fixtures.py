"""Every provider adapter over the jev-use request fixtures (v1 action ids, v2 element ids),
answered by a local stub and checked by the shared choose() validator.

The fixtures are the same ones the loop tests use (tests/fixtures/decision). A stub answers with
one of the request's own candidates - the adapter has to carry the fixture's observation and
criteria to the stub unchanged and turn the answer into scores choose() accepts.
"""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

from jevdive.decision import choose, validate_request
from jevdive.decision.drex import DrexConfig, DrexDecisionModel
from jevdive.decision.models import DecisionRequest
from jevdive.decision.openjev import OpenJevConfig, OpenJevDecisionModel
from jevdive.decision.typesafe import TypeSafeDecisionModel

FIXTURES = Path(__file__).parent / "fixtures" / "decision"
REQUESTS = ["jev-choice-request-v1.json", "jev-choice-request-v2.json"]


def fixture_request(name: str) -> DecisionRequest:
    return DecisionRequest.from_validated(validate_request(json.loads((FIXTURES / name).read_text(encoding="utf-8"))))


def answer_for(request: DecisionRequest, choice: str) -> tuple[str, dict[str, float]]:
    """One action candidate with mass 0.9, the rest split between the reserved ids."""
    others = [item["id"] for item in request.candidates if item["id"] != choice]
    probabilities = {choice: 0.9}
    for index, other in enumerate(others):
        probabilities[other] = round((0.1 - 0.01 * index) if index == 0 else 0.01, 4)
    return choice, probabilities


def action_of(request: DecisionRequest) -> str:
    return next(item["id"] for item in request.candidates if item["id"] not in {"reobserve", "abstain"})


# -- Drex ----------------------------------------------------------------------


@pytest.mark.parametrize("name", REQUESTS)
def test_drex_carries_the_fixture_observation_and_criteria_to_the_stub(name):
    request = fixture_request(name)
    choice, probabilities = answer_for(request, action_of(request))
    seen = {}

    def transport(url, body, headers, timeout):
        seen["body"] = json.loads(body)
        return {
            "answers": {"candidate": {"type": "choice", "choice": choice, "confidence": 0.9, "probabilities": probabilities}},
            "model": "drex-max",
        }

    scores = DrexDecisionModel(DrexConfig(api_key="secret"), transport=transport).score(request)
    assert seen["body"]["questions"]["candidate"]["instructions"] == request.goal
    assert seen["body"]["questions"]["candidate"]["criteria"] == request.criteria
    assert seen["body"]["state"]["observation"] == json.dumps(request.provider_observation(), separators=(",", ":"), ensure_ascii=False)
    assert scores.selected_id == choice
    result = choose(DrexDecisionModel(DrexConfig(api_key="secret"), transport=transport), request)
    assert result.kind == "selected" and result.selected_id == choice and result.model == "drex-max"


# -- OpenJev (the Kev / cua-s1 compatible server) -------------------------------


@pytest.mark.parametrize("name", REQUESTS)
def test_openjev_carries_the_fixture_wire_request_to_the_stub(name):
    request = fixture_request(name)
    choice, probabilities = answer_for(request, action_of(request))
    seen = {}

    def transport(url, body, headers, timeout):
        seen["url"], seen["body"], seen["headers"] = url, json.loads(body), headers
        return {
            "answers": {"candidate": {"type": "choice", "choice": choice, "confidence": 0.9, "probabilities": probabilities}},
            "model": "kev",
        }

    model = OpenJevDecisionModel(OpenJevConfig(base_url="http://127.0.0.1:8010", model="kev"), transport=transport)
    result = choose(model, request)
    assert seen["url"] == "http://127.0.0.1:8010/v1/systemone"
    assert seen["body"]["questions"]["candidate"]["instructions"] == request.goal
    assert seen["body"]["state"]["goal"] == request.goal and seen["body"]["state"]["schema"] == request.schema
    assert result.kind == "selected" and result.selected_id == choice


# -- TypeSafe ------------------------------------------------------------------


@pytest.mark.parametrize("name", REQUESTS)
def test_typesafe_carries_the_fixture_observation_and_criteria_to_the_stub(name, monkeypatch):
    request = fixture_request(name)
    choice, probabilities = answer_for(request, action_of(request))
    calls: list[dict] = []

    class Client:
        def system_one(self, **kwargs):
            calls.append(kwargs)
            answer = SimpleNamespace(choice=choice, confidence=0.9, probabilities=probabilities)
            return SimpleNamespace(choices={"candidate": answer}, model="jev-1")

    fake_sdk = types.ModuleType("typesafe_sdk")
    fake_sdk.Choice = lambda instructions, criteria: {"instructions": instructions, "criteria": criteria}
    monkeypatch.setitem(sys.modules, "typesafe_sdk", fake_sdk)

    model = TypeSafeDecisionModel(Client())
    result = choose(model, request)
    assert calls[0]["questions"]["candidate"]["instructions"] == request.goal
    assert calls[0]["questions"]["candidate"]["criteria"] == request.criteria
    assert calls[0]["state"]["observation"] == json.dumps(request.provider_observation(), separators=(",", ":"), ensure_ascii=False)
    assert result.kind == "selected" and result.selected_id == choice and result.model == "jev-1"
