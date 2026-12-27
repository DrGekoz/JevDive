"""The closed-candidate decision boundary and the DecisionRunner.

Fixtures come from the cua jev-use example (tests/fixtures/decision) and the
goldens there are asserted as-is: candidate IDs, slugs, risk phrases, request
validation, the four outcome kinds and capture-bound visual regions.
"""

from __future__ import annotations

import copy
import json
import math
from pathlib import Path

import pytest

from jevdive.decision import DecisionRunner, DriverError, MockDecisionModel, validate_request
from jevdive.decision.models import DecisionRequest, ModelScores, choose
from jevdive.decision.native import eligible_controls, risk_categories, slug
from jevdive.decision.native import NativeObservation
from jevdive.decision.openjev import (
    OpenJevConfig,
    OpenJevDecisionModel,
    OpenJevError,
    decision_request_wire,
    systemone_url,
    validate_openjev_base_url,
)
from jevdive.decision.regions import VisualObservationError, parse_visual_regions
from jevdive.decision.runner import STOPWORDS, window_changed

FIXTURES = Path(__file__).parent / "fixtures" / "decision"


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


# -- the vendored request boundary ---------------------------------------------


def test_v1_fixture_validates_and_the_provider_never_sees_executable_detail():
    validated = validate_request(fixture("jev-choice-request-v1.json"))
    assert set(validated) == {"schema", "goal", "capture_id", "regions", "history", "candidates"}
    assert [c["id"] for c in validated["candidates"]] == ["submit-form", "reobserve", "abstain"]
    request = DecisionRequest.from_validated(validated)
    observation = request.provider_observation()
    assert set(observation) == {"capture_id", "regions", "history"}
    assert "submit-form" not in json.dumps(observation)  # candidate IDs are the question, not the state
    assert "element_token" not in json.dumps(observation) and "tool" not in json.dumps(observation)


def test_v2_fixture_carries_snapshot_elements_and_candidate_sources():
    validated = validate_request(fixture("jev-choice-request-v2.json"))
    assert validated["snapshot_id"]
    assert validated["elements"] and all(set(e) == {"role_class", "label", "state"} for e in validated["elements"])
    sources = {c["id"]: c.get("source") for c in validated["candidates"]}
    assert sources["ax:button:increment"] == "ax" and sources["reobserve"] is None and sources["abstain"] is None
    request = DecisionRequest.from_validated(validated)
    observation = request.provider_observation()
    assert observation["snapshot_id"] == validated["snapshot_id"]
    assert observation["candidate_sources"] == {"ax:button:increment": "ax"}


def _broken(mutator):
    request = copy.deepcopy(fixture("jev-choice-request-v1.json"))
    mutator(request)
    return request


@pytest.mark.parametrize("request_body", [
    _broken(lambda r: r.update(extra=1)),
    _broken(lambda r: r.update(schema="cua.jev_choice_request_v9")),
    _broken(lambda r: r.update(goal="")),
    _broken(lambda r: r.update(capture_id="")),
    _broken(lambda r: r["candidates"].pop()),  # no abstain
    _broken(lambda r: r["candidates"].append({"id": "submit-form", "description": "again"})),
    _broken(lambda r: r["candidates"].__setitem__(0, {"id": "submit-form", "description": "x", "source": "ax"})),  # v1 has no source
    _broken(lambda r: r["candidates"].__setitem__(1, {"id": "reobserve", "description": "x", "source": "ax"})),
    _broken(lambda r: r["candidates"].append({"id": "two words", "description": "x"})),
    _broken(lambda r: r["regions"][0]["bounds"].__setitem__("x", 1.5)),
    _broken(lambda r: r["regions"][0].__setitem__("confidence", 2)),
    _broken(lambda r: r["regions"].append(dict(r["regions"][0]))),  # duplicate region id
    _broken(lambda r: r["history"].append({"selected_id": "submit-form", "tool": "click"})),
])
def test_invalid_requests_are_refused(request_body):
    with pytest.raises(ValueError):
        validate_request(request_body)


def test_v2_candidate_source_must_be_known():
    request = fixture("jev-choice-request-v2.json")
    request["candidates"][0]["source"] = "telepathy"
    with pytest.raises(ValueError):
        validate_request(request)


# -- the four outcome kinds ------------------------------------------------------


class Scripted:
    """A model that returns scripted probabilities, one per call."""

    name = "scripted"

    def __init__(self, *scores):
        self.scores = list(scores)
        self.requests = []

    def score(self, request):
        self.requests.append(request)
        pick = self.scores.pop(0) if len(self.scores) > 1 else self.scores[0]
        return pick(request) if callable(pick) else pick


def request_for(ids=("submit-form", "reobserve", "abstain")):
    body = fixture("jev-choice-request-v1.json")
    body["candidates"] = [{"id": i, "description": f"Choose {i}"} for i in ids]
    return DecisionRequest.from_validated(validate_request(body))


def test_mock_picks_the_first_offered_action_candidate():
    request = request_for()
    result = choose(MockDecisionModel(), request)
    assert result.kind == "selected" and result.selected_id == "submit-form"
    assert result.probabilities == {"submit-form": 1.0, "reobserve": 0.0, "abstain": 0.0}


def test_mock_never_picks_a_reserved_candidate_when_an_action_exists():
    request = request_for(("abstain", "reobserve", "only-action"))
    assert choose(MockDecisionModel(), request).selected_id == "only-action"  # skips the reserved rows
    request = request_for(("reobserve", "abstain"))
    assert choose(MockDecisionModel(), request).kind == "reobserve"


def test_reobserve_and_abstain_are_their_own_outcomes():
    request = request_for()
    reobserve = choose(Scripted(ModelScores({"submit-form": 0.1, "reobserve": 0.8, "abstain": 0.1}, "m")), request)
    abstain = choose(Scripted(ModelScores({"submit-form": 0.1, "reobserve": 0.1, "abstain": 0.8}, "m")), request)
    assert (reobserve.kind, reobserve.selected_id) == ("reobserve", "reobserve")
    assert (abstain.kind, abstain.selected_id) == ("abstain", "abstain")
    assert reobserve.to_wire()["schema"] == "cua.decision_choice_v1"


@pytest.mark.parametrize("scores", [
    {"submit-form": 0.5, "reobserve": 0.5, "abstain": 0.0},  # tied top score
    {"submit-form": 0.5, "reobserve": 0.2, "abstain": 0.1},  # mass 0.8
    {"submit-form": 1.2, "reobserve": -0.1, "abstain": -0.1},  # out of range
    {"submit-form": float("nan"), "reobserve": 0.5, "abstain": 0.5},
    {"submit-form": 1.0, "reobserve": 0.0},  # missing abstain
    {"submit-form": 0.5, "reobserve": 0.25, "abstain": 0.25, "extra": 0.0},  # unknown id
    {},
])
def test_malformed_scores_become_error_and_never_a_selection(scores):
    result = choose(Scripted(ModelScores(scores, "m")), request_for())
    assert result.kind == "error" and result.selected_id is None and result.reason == "model_error"


def test_selection_must_be_the_argmax():
    scores = ModelScores({"submit-form": 0.6, "reobserve": 0.3, "abstain": 0.1}, "m", selected_id="reobserve")
    assert choose(Scripted(scores), request_for()).kind == "error"


def test_confidence_outside_the_unit_interval_is_an_error():
    scores = ModelScores({"submit-form": 0.9, "reobserve": 0.05, "abstain": 0.05}, "m", confidence=1.5)
    assert choose(Scripted(scores), request_for()).kind == "error"


def test_a_raising_model_is_an_error_not_a_selection():
    class Broken:
        name = "broken"

        def score(self, request):
            raise RuntimeError("boom")

    result = choose(Broken(), request_for())
    assert result.kind == "error" and result.reason == "model_error" and result.probabilities == {}


def test_the_negative_fixture_can_only_abstain_when_the_model_says_so():
    request = DecisionRequest.from_validated(validate_request(fixture("jev-choice-negative-v1.json")))
    result = choose(Scripted(ModelScores({"region:save": 0.2, "reobserve": 0.2, "abstain": 0.6}, "m")), request)
    assert result.kind == "abstain"


# -- vendored native candidate rules (the golden fixture) ------------------------


def test_native_candidate_ids_match_the_golden_fixture():
    golden = fixture("native-candidate-ids-v1.json")
    for case in golden["cases"]:
        state = case["window_state"]
        observation = NativeObservation.from_window_state(state, expected_pid=state["pid"], expected_window_id=state["window_id"])
        ids = [control.id for control in eligible_controls(observation, case["platform"]).controls]
        assert ids == case["expected_ids"], case["name"]
    for label, expected in golden["slugs"].items():
        assert slug(label) == expected
    for label, expected in golden["risks"].items():
        assert sorted(risk_categories(label)) == expected


# -- vendored visual-region parsing ----------------------------------------------


def test_visual_regions_are_bound_to_their_capture_and_window():
    payload = fixture("parse-visual-regions-submit-v1.json")
    observation = parse_visual_regions(payload, expected_capture_id="capture-submit", expected_pid=7, expected_window_id=9)
    assert [r.id for r in observation.regions] == ["submit-text"]
    assert observation.screenshot_center(observation.regions[0]) == (350.0, 260.0)
    with pytest.raises(VisualObservationError) as stale:
        parse_visual_regions(payload, expected_capture_id="capture-other", expected_pid=7, expected_window_id=9)
    assert stale.value.code == "capture_mismatch"
    with pytest.raises(VisualObservationError):
        parse_visual_regions(payload, expected_capture_id="capture-submit", expected_pid=7, expected_window_id=10)


def test_ambiguous_visual_regions_keep_both_and_edge_case_text_is_untouched():
    ambiguous = parse_visual_regions(fixture("parse-visual-regions-ambiguous-v1.json"), expected_capture_id="capture-ambiguous", expected_pid=7, expected_window_id=9)
    assert [r.text for r in ambiguous.regions] == ["Submit", "Submit"]
    edge = parse_visual_regions(fixture("parse-visual-regions-null-and-case-v1.json"), expected_capture_id="capture-edge", expected_pid=7, expected_window_id=9)
    assert [r.text for r in edge.regions] == ["SUBMIT", "SUBMİT"]  # no case folding here: matching is the caller's rule


# -- the OpenJev-compatible HTTP adapter (local Kev / any System One server) ------


def test_systemone_url_accepts_base_v1_and_full_forms():
    assert systemone_url("http://127.0.0.1:8010") == "http://127.0.0.1:8010/v1/systemone"
    assert systemone_url("http://127.0.0.1:8010/v1") == "http://127.0.0.1:8010/v1/systemone"
    assert systemone_url("http://127.0.0.1:8010/v1/systemone") == "http://127.0.0.1:8010/v1/systemone"


@pytest.mark.parametrize("url,has_key,code", [
    ("", False, "missing_base_url"),
    ("ftp://example.com", False, "invalid_url"),
    ("https://user:pw@example.com", False, "invalid_url"),
    ("https://example.com/v1?x=1", False, "invalid_url"),
    ("http://example.com", True, "insecure_credentials"),
])
def test_openjev_base_url_rules(url, has_key, code):
    with pytest.raises(OpenJevError) as error:
        validate_openjev_base_url(url, has_api_key=has_key)
    assert error.value.code == code


def _openjev(responder):
    sent = []

    def transport(url, body, headers, timeout):
        sent.append((url, json.loads(body), headers, timeout))
        return responder(json.loads(body))

    config = OpenJevConfig(base_url="http://127.0.0.1:8010", model="kev", timeout_ms=1500)
    return OpenJevDecisionModel(config, transport=transport), sent


def test_openjev_adapter_posts_the_bounded_state_and_reads_scores():
    model, sent = _openjev(lambda body: {
        "model": "Kev-4B",
        "answers": {"candidate": {"type": "choice", "choice": "submit-form", "confidence": 0.91,
                                  "probabilities": {"submit-form": 0.91, "reobserve": 0.05, "abstain": 0.04}}},
    })
    request = request_for()
    scores = model.score(request)
    url, body, headers, timeout = sent[0]
    assert url == "http://127.0.0.1:8010/v1/systemone"
    assert body["state"]["goal"] == request.goal and "questions" in body
    assert body["questions"]["candidate"]["criteria"] == request.criteria
    assert "Authorization" not in headers and timeout == 1.5
    assert scores.probabilities["submit-form"] == 0.91 and scores.model == "Kev-4B"
    assert decision_request_wire(request)["capture_id"] == request.capture_id


@pytest.mark.parametrize("response", [
    {"model": "k"},
    {"answers": {}},
    {"answers": {"candidate": {"type": "rank"}}},
    {"answers": {"candidate": {"type": "choice", "choice": 7, "confidence": 0.5, "probabilities": {}}}},
    {"answers": {"candidate": {"type": "choice", "choice": "a", "confidence": 2, "probabilities": {}}}},
    {"answers": {"candidate": {"type": "choice", "choice": "a", "confidence": 0.5, "probabilities": []}}},
])
def test_openjev_malformed_responses_raise_and_never_become_a_choice(response):
    model, _ = _openjev(lambda body: response)
    with pytest.raises(OpenJevError):
        model.score(request_for())


def test_openjev_transport_failure_becomes_an_error_outcome_from_choose():
    def broken(body):
        raise OpenJevError("timeout", "OpenJev request timed out")

    model, _ = _openjev(broken)
    result = choose(model, request_for())
    assert result.kind == "error" and result.selected_id is None


# -- the runner: observe -> build -> ask -> validate -> gate -> dispatch -> verify --


def state(snapshot: str, labels: list[tuple[str, str]], *, pid: int = 10, window_id: int = 20, token_base: str | None = None) -> dict:
    """One get_window_state payload: (role, label) rows with frames inside the window."""
    elements = []
    for index, (role, label) in enumerate(labels):
        token_base = token_base or snapshot
        elements.append({
            "element_index": index,
            "role": role,
            "label": label,
            "enabled": True,
            "frame": {"x": 10, "y": 10 + index * 30, "w": 100, "h": 24},
            "element_token": f"{token_base}:{index}",
        })
    return {
        "pid": pid,
        "window_id": window_id,
        "snapshot_id": snapshot,
        "capture_id": f"cap-{snapshot}",
        "elements_complete": True,
        "window_bounds": {"x": 0, "y": 0, "width": 400, "height": max(600, 60 + len(labels) * 30)},
        "elements": elements,
    }


class FakeDriver:
    """Plays cua-driver: serves queued window states and records every call."""

    def __init__(self, *states: dict, refuse: str | None = None):
        self.states = list(states)
        self.calls: list[tuple[str, dict]] = []
        self.refuse = refuse

    def call(self, name, arguments=None, timeout=60.0):
        args = dict(arguments or {})
        self.calls.append((name, args))
        if name == "get_window_state":
            return self.states.pop(0) if len(self.states) > 1 else self.states[0]
        if name == "click":
            if self.refuse:
                raise DriverError(f"click refused: {self.refuse}", self.refuse)
            return {"effect": "sent"}
        raise AssertionError(f"unexpected tool {name}")

    @property
    def clicks(self):
        return [args for name, args in self.calls if name == "click"]


def picks(candidate: str, **weights):
    """A scripted model that puts `weights` on the named IDs (candidate gets the rest)."""
    return lambda request: ModelScores(
        {c["id"]: weights.get(c["id"], 0.0) for c in request.candidates if c["id"] != candidate}
        | {candidate: 1.0 - sum(weights.values())},
        "scripted",
    )


def test_selected_dispatches_one_capture_bound_click_and_verifies_from_a_fresh_observation():
    driver = FakeDriver(
        state("s00000001", [("Text", "Display is 0"), ("Button", "Seven"), ("Button", "Eight")]),
        state("s00000002", [("Text", "Display is 7"), ("Button", "Seven"), ("Button", "Eight")]),
    )
    events = []
    runner = DecisionRunner(driver, Scripted(picks("ax:button:seven")), on_event=events.append)
    result = runner.run("Press the Seven button", 10, 20)
    assert result.outcome == "verified" and result.steps == 1
    assert [name for name, _ in driver.calls] == ["get_window_state", "click", "get_window_state"]
    click = driver.clicks[0]
    assert click["element_token"] == "s00000001:1" and click["delivery_mode"] == "background"
    assert click["pid"] == 10 and click["window_id"] == 20
    assert "Display is 7" in result.detail
    phases = [e["phase"] for e in events if e["type"] == "decision"]
    assert phases == ["decided", "acting", "verified"]


def test_reobserve_abstain_and_error_dispatch_nothing():
    for pick, outcome in ((picks("reobserve"), "max_steps"), (picks("abstain"), "abstained"), (lambda r: ModelScores({}, "m"), "error")):
        driver = FakeDriver(state("s00000001", [("Text", "Display is 0"), ("Button", "Seven")]))
        runner = DecisionRunner(driver, Scripted(pick), max_steps=1)
        result = runner.run("Press the Seven button", 10, 20)
        assert result.outcome == outcome
        assert driver.clicks == []


def test_low_score_or_a_thin_margin_reobserves_instead_of_acting():
    driver = FakeDriver(state("s00000001", [("Text", "Display is 0"), ("Button", "Seven"), ("Button", "Eight")]))
    weak_scores = {"ax:button:seven": 0.5, "reobserve": 0.25, "abstain": 0.25}
    weak = lambda request: ModelScores({c["id"]: weak_scores.get(c["id"], 0.0) for c in request.candidates}, "m")
    result = DecisionRunner(driver, Scripted(weak), max_steps=1).run("Press the Seven button", 10, 20)
    assert result.outcome == "max_steps" and driver.clicks == []

    driver = FakeDriver(state("s00000001", [("Text", "Display is 0"), ("Button", "Seven"), ("Button", "Eight")]))
    thin_scores = {"ax:button:seven": 0.55, "reobserve": 0.45}
    thin = lambda request: ModelScores({c["id"]: thin_scores.get(c["id"], 0.0) for c in request.candidates}, "m")
    result = DecisionRunner(driver, Scripted(thin), max_steps=1).run("Press the Seven button", 10, 20)
    assert result.outcome == "max_steps" and driver.clicks == []  # 0.55 - 0.45 is under the 0.15 margin


def test_a_risky_candidate_waits_for_the_allow_gate():
    labels = [("Button", "Delete file"), ("Button", "Keep")]
    driver = FakeDriver(state("s00000001", labels), state("s00000002", [("Button", "Keep")]))
    asked = []
    runner = DecisionRunner(driver, Scripted(picks("ax:button:delete-file")), confirm=lambda text: asked.append(text) or False)
    result = runner.run("Delete file", 10, 20)
    assert result.outcome == "denied" and driver.clicks == []
    assert asked and "Delete file" in asked[0]

    driver = FakeDriver(state("s00000001", labels), state("s00000002", [("Button", "Keep")]))
    runner = DecisionRunner(driver, Scripted(picks("ax:button:delete-file")), confirm=lambda text: True)
    assert runner.run("Delete file", 10, 20).outcome == "verified"
    assert len(driver.clicks) == 1


def test_without_a_gate_risky_candidates_are_refused():
    driver = FakeDriver(state("s00000001", [("Button", "Delete file"), ("Button", "Keep")]))
    result = DecisionRunner(driver, Scripted(picks("ax:button:delete-file"))).run("Delete file", 10, 20)
    assert result.outcome == "denied" and driver.clicks == []


def test_a_refused_click_is_recorded_and_the_loop_reobserves():
    driver = FakeDriver(state("s00000001", [("Button", "Seven"), ("Button", "Eight")]), refuse="background_unavailable")
    result = DecisionRunner(driver, Scripted(picks("ax:button:seven")), max_steps=2).run("Press Seven", 10, 20)
    assert result.outcome == "max_steps" and [h["outcome"] for h in result.history] == ["failed", "failed"]


def test_stop_before_a_step_ends_the_run_without_observing():
    driver = FakeDriver(state("s00000001", [("Button", "Seven")]))
    result = DecisionRunner(driver, Scripted(picks("ax:button:seven")), should_stop=lambda: True).run("Press Seven", 10, 20)
    assert result.outcome == "stopped" and result.steps == 0 and driver.calls == []


def test_the_table_is_goal_ranked_capped_and_always_offers_reobserve_and_abstain():
    labels = [("Button", f"Button {i}") for i in range(40)] + [("Button", "Save")]
    driver = FakeDriver(state("s00000001", labels))
    seen = []

    class Capture:
        name = "capture"

        def score(self, request):
            seen.append(request)
            return ModelScores({c["id"]: (0.9 if c["id"] == "abstain" else 0.05) for c in request.candidates}, "capture")

    DecisionRunner(driver, Capture(), max_steps=1).run("Click Save", 10, 20)
    request = seen[0]
    ids = [c["id"] for c in request.candidates]
    assert ids[0] == "ax:button:save"  # the goal names it, so the cap cannot drop it
    assert ids[-3:] == ["look-at-screen", "reobserve", "abstain"]
    assert len(ids) == 24 + 2  # the synthesised rows come off the same ceiling
    assert all(c.get("source") == "ax" for c in request.candidates if c["id"].startswith("ax:"))
    assert all("source" not in c for c in request.candidates if not c["id"].startswith("ax:"))
    assert request.schema == "cua.jev_choice_request_v2"
    assert request.elements and all(set(e) == {"role_class", "label", "state"} for e in request.elements)
    assert "click" not in json.dumps(request.provider_observation())


def test_filler_words_never_rank_a_button_first():
    assert "the" in STOPWORDS and "button" in STOPWORDS
    labels = [("Button", "X to the exponent"), ("Button", "Seven")]
    driver = FakeDriver(state("s00000001", labels))
    seen = []

    class Capture:
        name = "capture"

        def score(self, request):
            seen.append(request)
            return ModelScores({c["id"]: (0.9 if c["id"] == "abstain" else 0.05) for c in request.candidates}, "capture")

    DecisionRunner(driver, Capture(), max_steps=1).run("Press the Seven button", 10, 20)
    assert seen[0].candidates[0]["id"] == "ax:button:seven"


def test_window_changed_reports_what_the_fresh_tree_shows():
    before = NativeObservation.from_window_state(state("s1", [("Text", "Display is 0"), ("Button", "Seven")]), expected_pid=10, expected_window_id=20)
    same = NativeObservation.from_window_state(state("s2", [("Text", "Display is 0"), ("Button", "Seven")]), expected_pid=10, expected_window_id=20)
    after = NativeObservation.from_window_state(state("s3", [("Text", "Display is 7"), ("Button", "Seven")]), expected_pid=10, expected_window_id=20)
    assert window_changed(before, same, None)[0] is False  # type: ignore[arg-type]
    changed, detail = window_changed(before, after, None)  # type: ignore[arg-type]
    assert changed is True and "Display is 7" in detail and "Display is 0" in detail
