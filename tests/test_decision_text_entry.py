"""Native CUA text actions use the model-selected field of one exact snapshot."""
import pytest

from jevdive.decision import DecisionRunner
from jevdive.decision.native import NativeObservation
from test_decision import FakeDriver, Scripted, picks, state


def observation(snapshot, fields, **kwargs):
    payload = state(snapshot, [(role, label) for role, label, _ in fields], **kwargs)
    for item, (_, _, value) in zip(payload["elements"], fields):
        item["value"] = value
    return NativeObservation.from_window_state(
        payload, expected_pid=payload["pid"], expected_window_id=payload["window_id"]
    )


def test_search_text_can_be_bound_to_the_model_selected_field_only():
    from jevdive.decision.text_entry import text_entries

    obs = observation("s00000001", [("Edit", "Document filter", ""),
                                      ("Edit", "Address and search bar", ""),
                                      ("Button", "Find", "")])
    choices = {entry.id: entry for entry in text_entries(obs, "windows", {"type_text": {}})}
    selected = choices["type:ax:text_input:address-and-search-bar"]
    assert len(choices) == 2
    assert selected.tool == "type_text"
    assert selected.arguments("elon musk") == {
        "pid": 10, "window_id": 20, "element_token": "s00000001:1",
        "delivery_mode": "background", "text": "elon musk", "literal": True,
    }


def test_verified_entry_uses_new_value_of_the_same_field_not_screen_label_changes():
    from jevdive.decision.text_entry import text_entries

    before = observation("s00000001", [("Edit", "Address and search bar", ""), ("Edit", "Other", "")])
    entry, _ = text_entries(before, "windows", {"type_text": {}})
    after = observation("s00000002", [("Edit", "Address and search bar", "elon musk"), ("Edit", "Other", "")])
    assert entry.verified(after, "elon musk", "windows")

    unrelated = observation("s00000003", [("Edit", "Address and search bar", ""), ("Edit", "Other", "elon musk"),
                                          ("Button", "Different label", "")])
    assert not entry.verified(unrelated, "elon musk", "windows")


def test_covered_window_offers_a_scoped_reveal_instead_of_blind_typing():
    from jevdive.decision.text_entry import reveal_target, text_entries

    payload = state("s00000005", [("Edit", "Address and search bar")], pid=99, window_id=60)
    payload.update(degraded=True, degraded_reason="chromium_occluded_possibly_stale: window covered",
                   elements_complete=False)
    obs = NativeObservation.from_window_state(payload, expected_pid=99, expected_window_id=60)
    tools = {"bring_to_front": {}, "type_text": {}}
    assert not text_entries(obs, "windows", tools)
    assert reveal_target(obs, tools) == {"pid": 99, "window_id": 60}
    assert reveal_target(obs, {"type_text": {}}) is None
    assert reveal_target(observation("s00000006", []), tools) is None


def test_a_set_value_only_driver_takes_value_and_never_the_wrong_snapshot_token():
    from jevdive.decision.text_entry import text_entries

    payload = state("s00000002", [("Edit", "Address"), ("Edit", "Expired")])
    payload["elements"][1]["element_token"] = "s00000001:1"
    obs = NativeObservation.from_window_state(payload, expected_pid=10, expected_window_id=20)
    (entry,) = text_entries(obs, "windows", {"set_value": {}})
    assert entry.tool == "set_value"
    assert entry.arguments("query") == {
        "pid": 10, "window_id": 20, "element_token": "s00000002:0",
        "delivery_mode": "background", "value": "query",
    }
    assert text_entries(obs, "windows", {"type": {}}) == ()


FIELD_ID = "type:ax:text_input:address"


class EntryDriver(FakeDriver):
    tools = {"type_text": {}, "bring_to_front": {}}

    def call(self, name, arguments=None, timeout=60.0):
        if name in self.tools:
            self.calls.append((name, dict(arguments or {})))
            return {"effect": "sent"}
        return super().call(name, arguments, timeout)


def field_state(snapshot, value="", other_value="", **kwargs):
    payload = state(snapshot, [("Edit", "Address"), ("Edit", "Other")], **kwargs)
    payload["elements"][0]["value"] = value
    payload["elements"][1]["value"] = other_value
    return payload


def occluded_state(snapshot, **kwargs):
    payload = state(snapshot, [], **kwargs)
    payload.update(degraded=True, degraded_reason="chromium_occluded_possibly_stale: covered", elements_complete=False)
    return payload


def test_bound_type_dispatch_uses_only_the_observed_token_and_reviewed_text():
    driver = EntryDriver(field_state("s00000001"), field_state("s00000002", "approved query"))
    seen = []

    def select(request):
        row = next(c for c in request.candidates if c["id"] == FIELD_ID)
        assert set(row) == {"id", "description"}
        assert "Address" in row["description"] and "empty" in row["description"]
        assert all(set(c) <= {"id", "description", "source"} for c in request.candidates)
        assert "s00000001:0" not in repr(request.candidates)
        assert "type-text" not in {c["id"] for c in request.candidates}
        return picks(FIELD_ID)(request)

    def review(text):
        assert driver.calls == [("get_window_state", driver.calls[0][1])]
        seen.append(text)
        return "approved query"

    runner = DecisionRunner(driver, Scripted(select), compose=lambda goal, history: "draft query", review=review)
    result = runner.run("Search elon musk", 10, 20)
    assert result.outcome == "verified" and result.steps == 1
    assert seen == ["draft query"]
    assert [name for name, _ in driver.calls] == ["get_window_state", "type_text", "get_window_state"]
    assert driver.calls[1][1] == {
        "pid": 10, "window_id": 20, "element_token": "s00000001:0",
        "delivery_mode": "background", "text": "approved query", "literal": True,
    }


def test_runner_does_not_verify_bound_typing_from_other_field_or_label_changes():
    after = field_state("s00000002", other_value="query")
    after["elements"].append(state("s00000002", [("Button", "Incidental change")])["elements"][0] | {
        "element_index": 2, "element_token": "s00000002:2",
    })
    driver = EntryDriver(field_state("s00000001"), after)
    runner = DecisionRunner(driver, Scripted(picks(FIELD_ID), picks("abstain")),
                            compose=lambda *_: "query", review=lambda text: text)
    result = runner.run("Search for query", 10, 20)
    assert result.outcome == "abstained" and result.steps == 2
    assert result.history == [{"selected_id": FIELD_ID, "outcome": "no_change"}]
    assert driver.calls[1][0] == "type_text"


def test_occluded_empty_window_offers_reveal_but_no_type_and_deny_sends_no_action():
    driver = EntryDriver(occluded_state("s00000001"))
    prompts = []

    def select(request):
        ids = [c["id"] for c in request.candidates]
        assert not any(i == "type-text" or i.startswith("type:") for i in ids)
        assert ids.count("reveal-window") == 1
        return picks("reveal-window")(request)

    runner = DecisionRunner(driver, Scripted(select), compose=lambda *_: "never",
                            confirm=lambda message: prompts.append(message) or False)
    assert runner.run("Search elon musk", 10, 20).outcome == "denied"
    assert len(prompts) == 1 and "Allow" in prompts[0]
    assert [name for name, _ in driver.calls] == ["get_window_state"]


def test_allowed_reveal_recovers_window_and_next_selection_uses_a_fresh_token():
    driver = EntryDriver(occluded_state("s00000001"), field_state("s00000002"), field_state("s00000003", "query"))
    prompts = []

    def select_after_reveal(request):
        assert request.snapshot_id == "s00000002"
        assert "reveal-window" not in {c["id"] for c in request.candidates}
        return picks(FIELD_ID)(request)

    runner = DecisionRunner(driver, Scripted(picks("reveal-window"), select_after_reveal),
                            confirm=lambda message: prompts.append(message) or True,
                            compose=lambda *_: "query", review=lambda text: text)
    result = runner.run("Search for query", 10, 20)
    assert result.outcome == "verified" and result.steps == 2
    assert result.history[0] == {"selected_id": "reveal-window", "outcome": "recovered"}
    assert len(prompts) == 1
    assert driver.calls[1] == ("bring_to_front", {"pid": 10, "window_id": 20})
    assert [(name, args.get("element_token")) for name, args in driver.calls] == [
        ("get_window_state", None), ("bring_to_front", None), ("get_window_state", None),
        ("type_text", "s00000002:0"), ("get_window_state", None),
    ]


def test_clicking_a_field_is_only_focus_not_completion_even_if_the_tree_changes():
    after = state("s00000002", [("Edit", "Address"), ("Text", "Search suggestions")])
    driver = EntryDriver(field_state("s00000001"), after)
    field = "ax:text_input:address"

    def pick_focus(request):
        description = next(c["description"] for c in request.candidates if c["id"] == field)
        assert "put the cursor" in description.lower() and "type into" not in description.lower()
        return picks(field)(request)

    result = DecisionRunner(driver, Scripted(pick_focus, picks("abstain"))).run("Search for query", 10, 20)
    assert result.outcome == "abstained" and result.steps == 2
    assert len(driver.clicks) == 1
    assert result.history == [{"selected_id": field, "outcome": "focus_attempted"}]


def test_type_rows_share_the_budget_and_an_unbound_field_is_not_a_fallback():
    payload = state("s00000001", [("Edit", "Unbound"), ("Edit", "Address"), ("Button", "Find")])
    payload["elements"][0]["element_token"] = "s00000000:0"
    driver = EntryDriver(payload)
    runner = DecisionRunner(driver, Scripted(picks("abstain")), max_candidates=3, compose=lambda *_: "query")
    rows = runner.candidates(runner.observe(10, 20), 20, "Search Address")
    ids = {c.id for c in rows}
    assert len(rows) == 5  # three actions, plus the two reserved rows
    assert FIELD_ID in ids and "type:ax:text_input:unbound" not in ids and "type-text" not in ids
    bound = next(c for c in rows if c.id == FIELD_ID)
    assert bound.arguments["element_token"] == "s00000001:1"
    assert bound.arguments["pid"] == 10
    with pytest.raises(TypeError):
        bound.arguments["element_token"] = "s00000000:0"


def test_reveal_never_reuses_the_pre_reveal_snapshot_or_reports_success_by_itself():
    driver = EntryDriver(occluded_state("s00000001"), field_state("s00000001"), field_state("s00000002"))
    model = Scripted(picks("reveal-window"), picks("abstain"))
    result = DecisionRunner(driver, model, confirm=lambda _: True, compose=lambda *_: "query").run(
        "Search for query", 10, 20,
    )
    assert result.outcome == "abstained" and result.steps == 3
    assert result.history == [{"selected_id": "reveal-window", "outcome": "no_change"}]
    # the abstain is re-asked once against the full action list, on the same snapshot
    assert [request.snapshot_id for request in model.requests] == ["s00000001", "s00000002", "s00000002"]
    assert [name for name, _ in driver.calls] == ["get_window_state", "bring_to_front", "get_window_state", "get_window_state"]


@pytest.mark.parametrize("review", [None, lambda text: ""])
def test_bound_type_requires_explicit_nonempty_review(review):
    driver = EntryDriver(field_state("s00000001"))
    runner = DecisionRunner(driver, Scripted(picks(FIELD_ID)), compose=lambda *_: "draft", review=review)
    assert runner.run("Write a query", 10, 20).outcome == "denied"
    assert [name for name, _ in driver.calls] == ["get_window_state"]


def test_llm_escalation_chooses_the_same_id_without_receiving_executable_rows():
    driver = EntryDriver(field_state("s00000001"), field_state("s00000002", "query"))

    def escalate(goal, observation, candidates, history, screenshot):
        row = next(candidate for candidate in candidates if candidate.id == FIELD_ID)
        assert row.arguments == {} and row.tool is None and row.text_entry is None
        return row.id

    result = DecisionRunner(driver, Scripted(picks("abstain")), compose=lambda *_: "query",
                            review=lambda text: text, escalate=escalate).run("Write a query", 10, 20)
    assert result.outcome == "verified" and result.model == "llm"
    assert driver.calls[1][1]["element_token"] == "s00000001:0"