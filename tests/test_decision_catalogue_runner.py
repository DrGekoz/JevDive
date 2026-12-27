"""The catalogue offers only tools with locally bound arguments."""
import json

from jevdive.decision import DecisionRunner
from jevdive.decision import catalogue
from jevdive.decision.native import NativeObservation
from test_decision import FakeDriver, Scripted, picks, state

NAV = "cua:browser_navigate"
COPY = "cua:clipboard_write"


class CatalogueDriver(FakeDriver):
    tools = json.loads(catalogue.SNAPSHOT.read_text(encoding="utf-8"))

    def __init__(self, *states):
        super().__init__(*states)
        self.url = "https://before.example"
        self.clipboard = ""

    def call(self, name, arguments=None, timeout=60.0):
        if name == "get_window_state":
            return super().call(name, arguments, timeout)
        args = dict(arguments or {})
        self.calls.append((name, args))
        if name == "get_browser_state":
            return {"target_id": "observed-target", "tabs": [{"tab_id": "observed-tab", "active": True, "url": self.url}], "url": self.url}
        if name == "browser_navigate":
            self.url = args["url"]
        if name == "clipboard_write":
            self.clipboard = args["text"]
        if name == "clipboard_read":
            return {"text": self.clipboard, "types": ["text/plain"]}
        return {"effect": "sent"}


def observed(**extras):
    payload = state("s00000001", [("Edit", "Address")]) | extras
    return NativeObservation.from_window_state(payload, expected_pid=10, expected_window_id=20)


def test_go_to_domain_reads_the_bound_tab_then_dispatches_frozen_https_url():
    driver = CatalogueDriver(state("s00000001", []), state("s00000002", []))

    def first(req):
        ids = {row["id"] for row in req.candidates}
        assert "cua:get_browser_state" in ids and NAV not in ids
        return picks("cua:get_browser_state")(req)

    def second(req):
        row = next(r for r in req.candidates if r["id"] == NAV)
        assert set(row) == {"id", "description"} and "observed-target" not in repr(row)
        return picks(NAV)(req)

    decisions = []
    runner = DecisionRunner(driver, Scripted(first, second), confirm=lambda prompt: decisions.append(prompt) or True)
    result = runner.run("go to example.com", 10, 20)
    assert result.outcome == "verified" and len(decisions) == 1
    assert ("browser_navigate", {"target_id": "observed-target", "tab_id": "observed-tab", "url": "https://example.com", "session": "jevdive"}) in driver.calls
    assert result.history[0] == {"selected_id": "cua:get_browser_state", "outcome": "observed"}


def test_copy_this_binds_only_the_observed_selection_and_requires_allow():
    payload = state("s00000001", []) | {"selected_text": "Selected sentence"}
    denied = CatalogueDriver(payload)
    runner = DecisionRunner(denied, Scripted(picks(COPY)), confirm=lambda _: False)
    assert runner.run("copy this", 10, 20).outcome == "denied"
    assert denied.clipboard == ""
    allowed = CatalogueDriver(payload)
    runner = DecisionRunner(allowed, Scripted(picks(COPY)), confirm=lambda _: True)
    assert runner.run("copy this", 10, 20).outcome == "verified"
    assert ("clipboard_write", {"text": "Selected sentence", "session": "jevdive"}) in allowed.calls
    assert COPY not in {row.id for row in runner.candidates(observed(), 20, "copy this")}


def test_unsafe_unknown_missing_and_unbound_actions_are_never_offered():
    runner = DecisionRunner(CatalogueDriver(), Scripted())
    banned = {"cua:" + tool for tool in ("browser_download", "browser_set_input_files", "set_config", "run_steps",
                                        "run_script", "start_recording", "move_cursor", "browser_navigate")}
    goal = "set_config run_steps run_script start_recording move_cursor browser_download browser_set_input_files go to example.com"
    assert banned.isdisjoint(row.id for row in runner.candidates(observed(), 20, goal))
    driver = CatalogueDriver(state("s00000001", []))
    runner = DecisionRunner(driver, Scripted(picks(NAV)), max_steps=1, confirm=lambda _: True)
    assert runner.run("unrelated request", 10, 20).outcome != "verified"
    assert all(name == "get_window_state" for name, _ in driver.calls)


def test_read_fallback_and_catalogue_cap_reserve_action_budget():
    runner = DecisionRunner(CatalogueDriver(), Scripted(), max_candidates=8, compose=lambda *_: "text")
    rows = runner.candidates(observed(), 20, "unrelated request")
    assert len(rows) == 10
    assert {row.id for row in rows} >= {"type:ax:text_input:address", "cua:get_window_state", "cua:list_windows"}
    assert len([row for row in rows if row.id.startswith("cua:")]) <= 8
