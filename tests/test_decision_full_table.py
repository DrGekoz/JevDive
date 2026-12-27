"""The full action list: when the shortlist does not settle it, Jev gets every action CUA can perform."""

from jevdive.decision import DecisionRunner, catalogue
from jevdive.decision import request as wire
from test_decision import Scripted, picks, state
from test_decision_catalogue_runner import CatalogueDriver, observed


def test_wide_table_offers_every_bindable_action_and_stays_inside_the_wire_ceiling():
    driver = CatalogueDriver(state("s00000001", [("Edit", "Address")]))
    runner = DecisionRunner(driver, Scripted(picks("abstain")))
    observation = observed()
    shortlist = runner.candidates(observation, 20, "open the browser keys")
    wide = runner.candidates(observation, 20, "open the browser keys", wide=True)
    offered_short = {row.id for row in shortlist if row.id.startswith("cua:")}
    offered_wide = {row.id for row in wide if row.id.startswith("cua:")}
    assert offered_short < offered_wide  # the shortlist is a subset: wide adds the rest
    assert len(offered_wide) >= 8  # every offerable tool whose arguments bind to this observation
    assert offered_wide <= set(catalogue.candidate_ids(driver.tools))  # nothing invented
    assert len(wide) > len(shortlist) and len(wide) <= wire.MAX_CANDIDATES


def test_wide_table_carries_every_key_sequence_not_just_the_scored_ones():
    driver = CatalogueDriver(state("s00000001", [("Edit", "Address")]))
    runner = DecisionRunner(driver, Scripted(picks("abstain")), press=lambda keys: None)
    observation = observed()
    narrow = {row.id for row in runner.candidates(observation, 20, "new tab") if row.id.startswith("key:")}
    wide = {row.id for row in runner.candidates(observation, 20, "new tab", wide=True) if row.id.startswith("key:")}
    assert narrow and narrow < wide and len(wide) > 6


def test_an_abstain_on_the_shortlist_re_asks_against_the_full_action_list():
    driver = CatalogueDriver(state("s00000001", [("Edit", "Address")]), state("s00000002", [("Edit", "Address")]))
    events = []
    runner = DecisionRunner(driver, Scripted(picks("abstain")), on_event=events.append)
    observation = observed()
    narrow = {row.id for row in runner.candidates(observation, 20, "press the seven button")}
    wide_only = [row.id for row in runner.candidates(observation, 20, "press the seven button", wide=True)
                 if row.id.startswith("cua:") and row.id not in narrow]
    assert wide_only
    pick = wide_only[0]
    seen = []

    def model(req):
        ids = [row["id"] for row in req.candidates]
        seen.append(len(ids))
        if pick not in ids:  # the shortlist pass: nothing here to choose
            return picks("abstain")(req)
        return picks(pick)(req)

    runner.model = Scripted(model)
    result = runner.run("press the seven button", 10, 20)
    phases = [event.get("phase") for event in events if event.get("type") == "decision"]
    assert "full_table" in phases
    assert seen[0] < seen[1]  # the second ask offered the full action list
    assert any(name == pick.split(":", 1)[1] for name, _ in driver.calls)  # the wide-only action ran
    assert result.steps == 2  # and the next step went back to the shortlist
