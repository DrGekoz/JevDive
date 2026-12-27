"""Synthesised decision candidates: key actions, app launches and look-at-screen.

Opera GX exposes an empty accessibility tree, so the closed table used to be
type-text + reobserve + abstain and the loop could only give up. These tests pin
the rows the runner now builds for itself, the ``need_screen`` outcome and the
one-shot screenshot re-ask, without ever touching the network.
"""

from __future__ import annotations

import pytest

from jevdive.decision import Candidate, DecisionRunner, ModelScores
from jevdive.decision.guard import ActionGuard, GuardRejected
from jevdive.decision.native import NativeObservation
from jevdive.decision.runner import (
    APP_PREFIX,
    KEY_PREFIX,
    LOOK_AT_SCREEN_ID,
    MAX_CANDIDATES,
    key_actions,
)

from test_decision import FakeDriver, Scripted, picks, state

EMPTY_TREE: list[tuple[str, str]] = []  # what a Chromium window with no exposed controls looks like
NOTE = "C:/Windows/System32/notepad.exe"


def observation(pid: int = 10, window_id: int = 20) -> NativeObservation:
    payload = state("s00000001", [])
    return NativeObservation.from_window_state(payload, expected_pid=pid, expected_window_id=window_id)


def window(snapshot: str, markdown: str, labels: list[tuple[str, str]] | None = None, **kwargs) -> dict:
    """A get_window_state payload whose tree markdown carries the window title."""
    payload = state(snapshot, list(labels or []), **kwargs)
    payload["tree_markdown"] = markdown
    return payload


def ids_for(goal: str, **kwargs) -> list[str]:
    runner = DecisionRunner(FakeDriver(state("s00000001", [])), Scripted(picks("abstain")), **kwargs)
    return [candidate.id for candidate in runner.candidates(observation(), 20, goal)]


def row(goal: str, candidate_id: str, **kwargs) -> Candidate:
    runner = DecisionRunner(FakeDriver(state("s00000001", [])), Scripted(picks("abstain")), **kwargs)
    return next(c for c in runner.candidates(observation(), 20, goal) if c.id == candidate_id)


# -- the key table ---------------------------------------------------------------


def test_the_key_table_only_carries_plain_key_sequences():
    rows = key_actions()
    table_ids = {row[0] for row in rows}
    assert "tab.new" in table_ids and "tab.close" in table_ids
    # a scroll distance and an app launch both need an argument the model must not supply
    assert "scroll.down" not in table_ids
    assert "open.file.explorer" not in table_ids
    for action_id, done, keys, id_words, phrase_words in rows:
        assert keys and all(step for step in keys)
        assert id_words and phrase_words is not None and done


def test_a_new_tab_goal_offers_the_ctrl_t_keystroke_first():
    ids = ids_for("new tab", press=lambda keys: None)
    assert ids[0] == f"{KEY_PREFIX}tab-new"
    assert row("new tab", "key:tab-new", press=lambda keys: None).arguments["steps"] == [["ctrl", "t"]]


def test_a_close_tab_goal_offers_ctrl_w():
    assert f"{KEY_PREFIX}tab-close" in ids_for("close tab", press=lambda keys: None)
    assert row("close tab", "key:tab-close", press=lambda keys: None).arguments["steps"] == [["ctrl", "w"]]


def test_an_unrelated_goal_is_offered_no_synthesised_action():
    ids = ids_for("what is the weather today", press=lambda keys: None, apps={"notepad": NOTE}.get)
    assert not [i for i in ids if i.startswith(KEY_PREFIX) or i.startswith(APP_PREFIX)]
    assert ids == [LOOK_AT_SCREEN_ID, "reobserve", "abstain"]


def test_key_rows_are_not_offered_without_a_press_executor():
    ids = ids_for("new tab")  # no press= callback: nothing could run the keystroke
    assert not [i for i in ids if i.startswith(KEY_PREFIX)]
    assert LOOK_AT_SCREEN_ID in ids


# -- app launches ----------------------------------------------------------------


def test_a_goal_that_names_an_installed_app_offers_that_launch():
    ids = ids_for("open notepad", apps={"notepad": NOTE}.get)
    assert ids[0] == f"{APP_PREFIX}notepad"
    assert row("open notepad", "app:notepad", apps={"notepad": NOTE}.get).arguments["target"] == NOTE


def test_an_app_name_is_preferred_over_its_words():
    ids = ids_for("open opera gx please", apps={"opera gx": "C:/Opera GX/opera.exe"}.get)
    assert f"{APP_PREFIX}opera-gx" in ids


def test_no_app_row_without_a_resolver_or_a_match():
    assert not [i for i in ids_for("open notepad") if i.startswith(APP_PREFIX)]
    assert not [i for i in ids_for("open notepad", apps=lambda name: None) if i.startswith(APP_PREFIX)]


def test_a_failing_app_lookup_never_breaks_the_table():
    def broken(name: str):
        raise RuntimeError("registry unavailable")

    ids = ids_for("open notepad", apps=broken)
    assert ids == [LOOK_AT_SCREEN_ID, "reobserve", "abstain"]


# -- look-at-screen: a question, never an action ---------------------------------


def test_look_at_screen_is_always_offered_even_with_an_empty_tree():
    ids = ids_for("anything at all")
    assert LOOK_AT_SCREEN_ID in ids
    assert ids[-3:] == [LOOK_AT_SCREEN_ID, "reobserve", "abstain"]


def test_look_at_screen_returns_need_screen_and_touches_nothing():
    driver = FakeDriver(state("s00000001", []))
    events: list[dict] = []
    runner = DecisionRunner(driver, Scripted(picks(LOOK_AT_SCREEN_ID)), on_event=events.append)

    result = runner.run("what is on this screen", 10, 20)

    assert result.outcome == "need_screen" and result.steps == 1
    assert [name for name, _ in driver.calls] == ["get_window_state"]  # no click, no typing
    assert result.history == [{"selected_id": LOOK_AT_SCREEN_ID, "outcome": "need_screen"}]
    assert "need_screen" in [e["phase"] for e in events if e["type"] == "decision"]


def test_a_need_screen_run_is_re_asked_with_the_image():
    driver = FakeDriver(state("s00000001", []))
    shots = []

    def screen() -> bytes:
        shots.append(b"screen-image")
        return b"screen-image"

    model = Scripted(picks(LOOK_AT_SCREEN_ID))
    runner = DecisionRunner(driver, model, screen=screen, max_steps=1)

    first = runner.run("what is on this screen", 10, 20)
    assert first.outcome == "need_screen" and model.requests[0].screenshot is None

    second = runner.run("what is on this screen", 10, 20, history=first.history, with_screen=True)
    assert model.requests[-1].screenshot == b"screen-image"
    assert second.outcome == "need_screen" and shots == [b"screen-image"]  # asked again, still nothing acted on


def test_with_screen_without_a_capture_carries_no_image_and_still_runs():
    driver = FakeDriver(state("s00000001", []))
    model = Scripted(picks(LOOK_AT_SCREEN_ID))
    result = DecisionRunner(driver, model, max_steps=1).run("what is on this screen", 10, 20, with_screen=True)
    assert result.outcome == "need_screen" and model.requests[0].screenshot is None


# -- the screenshot tier: one text-only -> image re-ask --------------------------


def test_a_text_only_abstain_is_re_asked_once_with_the_screen():
    driver = FakeDriver(state("s00000001", [("Button", "Seven")]))
    shots = []

    def screen() -> bytes:
        shots.append(b"step-image")
        return b"step-image"

    model = Scripted(picks("abstain"))
    events: list[dict] = []
    result = DecisionRunner(driver, model, screen=screen, on_event=events.append, max_steps=1).run(
        "Press the Seven button", 10, 20
    )

    assert result.outcome == "abstained"  # the image did not help, so the loop still stops
    assert [e["phase"] for e in events if e["type"] == "decision"] == ["decided", "screen_retry", "decided"]
    assert len(model.requests) == 2 and model.requests[0].screenshot is None
    assert model.requests[1].screenshot == b"step-image"
    assert shots == [b"step-image"]  # captured once, not once per attempt


def test_no_re_ask_when_there_is_no_screenshot_to_take():
    driver = FakeDriver(state("s00000001", [("Button", "Seven")]))
    model = Scripted(picks("abstain"))
    events: list[dict] = []
    result = DecisionRunner(driver, model, on_event=events.append, max_steps=1).run("Press the Seven button", 10, 20)

    assert result.outcome == "abstained"
    assert "screen_retry" not in [e["phase"] for e in events if e["type"] == "decision"]
    assert len(model.requests) == 1


def test_a_decision_that_already_saw_a_screenshot_is_not_re_asked():
    driver = FakeDriver(state("s00000001", [("Button", "Seven")]))
    model = Scripted(picks("abstain"))
    events: list[dict] = []
    runner = DecisionRunner(
        driver, model, capture=lambda: b"step-image", screen=lambda: b"other-image", on_event=events.append, max_steps=1
    )
    runner.run("Press the Seven button", 10, 20)

    assert model.requests[0].screenshot == b"step-image"
    assert len(model.requests) == 1 and "screen_retry" not in [e["phase"] for e in events]


def test_a_low_confidence_selection_is_re_asked_with_the_screen():
    driver = FakeDriver(state("s00000001", [("Button", "Seven"), ("Button", "Eight")]))
    weak = {"ax:button:seven": 0.5, "reobserve": 0.25, "abstain": 0.25}

    def scores(request):
        return ModelScores({c["id"]: weak.get(c["id"], 0.0) for c in request.candidates}, "scripted")

    # the retry's answer is confident, so the second decision settles the step
    strong = {"ax:button:seven": 0.9, "reobserve": 0.05, "abstain": 0.05}

    def retry_scores(request):
        return ModelScores({c["id"]: strong.get(c["id"], 0.0) for c in request.candidates}, "scripted")

    driver.states = [
        state("s00000001", [("Text", "Display is 0"), ("Button", "Seven"), ("Button", "Eight")]),
        state("s00000002", [("Text", "Display is 7"), ("Button", "Seven"), ("Button", "Eight")]),
    ]
    model = Scripted(scores, retry_scores)
    events: list[dict] = []
    result = DecisionRunner(driver, model, screen=lambda: b"step-image", on_event=events.append, max_steps=2).run(
        "Press the Seven button", 10, 20
    )

    assert result.outcome == "verified" and result.steps == 1
    assert [e["phase"] for e in events if e["type"] == "decision"] == [
        "decided",
        "low_confidence",
        "screen_retry",
        "decided",
        "acting",
        "verified",
    ]
    assert model.requests[1].screenshot == b"step-image"


def test_the_screenshot_tier_runs_before_the_llm_escalation():
    driver = FakeDriver(
        state("s00000001", [("Button", "Seven")]),
        state("s00000002", [("Button", "Seven"), ("Button", "Eight")]),
    )
    model = Scripted(picks("abstain"))
    handed: list[bytes | None] = []

    def escalate(goal, observation, candidates, history, screenshot):
        handed.append(screenshot)
        return "ax:button:seven"

    events: list[dict] = []
    result = DecisionRunner(
        driver, model, screen=lambda: b"step-image", escalate=escalate, on_event=events.append
    ).run("Press the Seven button", 10, 20)

    assert result.outcome == "verified" and result.model == "llm"
    assert handed == [b"step-image"]  # the LLM got the re-ask's image, not a fresh text-only turn
    assert [e["phase"] for e in events if e["type"] == "decision"] == [
        "decided",
        "screen_retry",
        "decided",
        "escalated",
        "acting",
        "verified",
    ]


# -- executing a synthesised row -------------------------------------------------


def test_a_key_candidate_presses_the_keys_and_verifies_the_window():
    driver = FakeDriver(
        state("s00000001", [("Text", "Home page")]),
        state("s00000002", [("Text", "New tab page")]),
    )
    pressed: list[list[str]] = []
    result = DecisionRunner(driver, Scripted(picks("key:tab-new")), press=pressed.append).run("open a new tab", 10, 20)

    assert result.outcome == "verified" and result.steps == 1
    assert pressed == [["ctrl", "t"]]  # the commands table's own key step
    assert [name for name, _ in driver.calls] == ["get_window_state", "get_window_state"]  # nothing was clicked
    assert result.history == [{"selected_id": "key:tab-new", "outcome": "verified"}]


def test_an_app_candidate_starts_the_program_and_verifies_the_window():
    driver = FakeDriver(
        state("s00000001", [("Text", "JevDive")]),
        state("s00000002", [("Text", "Untitled - Notepad")]),
    )
    started: list[str] = []
    result = DecisionRunner(
        driver, Scripted(picks("app:notepad")), start=started.append, apps={"notepad": NOTE}.get
    ).run("open notepad", 10, 20)

    assert result.outcome == "verified"
    assert started == [NOTE]
    assert result.history == [{"selected_id": "app:notepad", "outcome": "verified"}]


def test_an_empty_tree_still_verifies_when_its_tree_markdown_changed():
    # A Chromium window (Opera GX) reports no labelled elements, so the title line in
    # the tree markdown is the only proof the keystroke landed.
    driver = FakeDriver(
        window("gx1", "Window: Home - Opera GX"),
        window("gx2", "Window: New Tab - Opera GX"),
    )
    pressed: list[list[str]] = []
    result = DecisionRunner(driver, Scripted(picks("key:tab-new")), press=pressed.append).run("new tab", 10, 20)

    assert result.outcome == "verified" and pressed == [["ctrl", "t"]]
    assert "accessibility tree changed" in result.detail


def test_a_key_press_that_changes_nothing_is_recorded_and_the_loop_carries_on():
    driver = FakeDriver(state("s00000001", [("Text", "Home page")]))
    pressed: list[list[str]] = []
    result = DecisionRunner(driver, Scripted(picks("key:tab-new")), press=pressed.append, max_steps=1).run(
        "open a new tab", 10, 20
    )

    assert result.outcome == "max_steps" and pressed == [["ctrl", "t"]]
    assert result.history == [{"selected_id": "key:tab-new", "outcome": "no_change"}]


# -- the guard still decides what may run ----------------------------------------


def test_a_synthesised_id_that_was_not_offered_is_never_dispatched():
    guard = ActionGuard()
    offered = [Candidate("key:tab-new", "Press ctrl+t", arguments={"steps": [["ctrl", "t"]]})]
    with pytest.raises(GuardRejected, match="offered"):
        guard.approve("s00000001", "key:tab-close", offered, confirmed=True)

    driver = FakeDriver(state("s00000001", [("Button", "Seven")]))
    pressed: list[list[str]] = []
    result = DecisionRunner(
        driver,
        Scripted(picks("abstain")),
        press=pressed.append,
        escalate=lambda *args: "key:tab-close",  # the LLM tries an ID this goal never offered
    ).run("Press the Seven button", 10, 20)

    assert result.outcome == "abstained" and pressed == []


def test_synthesised_rows_share_the_candidate_ceiling_and_keep_the_reserved_tail():
    labels = [("Button", f"Button {index}") for index in range(40)]
    driver = FakeDriver(state("s00000001", labels))
    runner = DecisionRunner(
        driver,
        Scripted(picks("abstain")),
        press=lambda keys: None,
        apps={"notepad": NOTE}.get,
    )
    ids = [candidate.id for candidate in runner.candidates(runner.observe(10, 20), 20, "new tab")]

    assert len(ids) <= MAX_CANDIDATES + 2  # MAX_CANDIDATES stays the ceiling, reserved rows add two
    assert ids[-3:] == [LOOK_AT_SCREEN_ID, "reobserve", "abstain"]
    assert sum(1 for i in ids if i.startswith("ax:")) == MAX_CANDIDATES - 7
