"""Native CUA text actions use the model-selected field of one exact snapshot."""
from jevdive.decision.native import NativeObservation
from test_decision import state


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