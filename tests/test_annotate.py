"""Every reply is shown on screen as an annotation chosen by the decision model, not printed in the bar."""

from __future__ import annotations

from jevdive import annotate
from jevdive.decision.models import ModelScores


class Picker:
    """A decision model that picks one candidate id with a fixed confidence."""

    name = "scripted"

    def __init__(self, top, confidence=0.9):
        self.top = top
        self.confidence = confidence
        self.asked = []

    def score(self, request):
        self.asked.append(request)
        rest = (1.0 - self.confidence) / max(1, len(request.criteria) - 1)
        return ModelScores({k: (self.confidence if k == self.top else rest) for k in request.criteria}, self.name)


class Broken:
    name = "broken"

    def score(self, request):
        raise RuntimeError("no decision provider")


class Board:
    """An overlay that records what it was asked to draw."""

    def __init__(self):
        self.ops = []

    def point(self, x, y, label):
        self.ops.append(("point", x, y, label))

    def annotate(self, shape, geom, text, color):
        self.ops.append((shape, geom, text, color))

    def say(self, text):
        self.ops.append(("say", text))

    def clear(self):
        self.ops.append(("clear",))

    def pulse(self, x, y):
        self.ops.append(("pulse", x, y))

    def style(self, background, color):
        self.ops.append(("style", background, color))


ANCHOR = annotate.Anchor((100, 200, 300, 260), "Save")


def test_the_decision_model_picks_the_style_and_the_anchor_comes_from_the_screen():
    picker = Picker("box")
    assert annotate.decide(picker, "The Save button is ready.", ANCHOR) == "box"
    goal = picker.asked[0].goal
    assert '"Save"' in goal and "The Save button is ready." in goal  # the model sees the reply and the anchor
    assert annotate.decide(Picker("arrow"), "The Save button is ready.", ANCHOR) == "arrow"
    assert annotate.decide(Picker("circle"), "The Save button is ready.", ANCHOR) == "circle"
    assert annotate.decide(Picker("point"), "Look here.", ANCHOR) == "point"
    assert annotate.decide(Picker("none"), "A long list of steps...", ANCHOR) == "none"


def test_with_nothing_to_anchor_only_text_and_none_are_offered():
    picker = Picker("box")
    offered = [c["id"] for c in annotate.build_request("Done.", None)["candidates"]]
    assert offered == ["text", "none"]
    assert annotate.decide(picker, "Done.", None) == "text"  # a shape can never be chosen without an anchor
    assert annotate.decide(Picker("none"), "A long list...", None) == "none"


def test_an_unsure_or_failing_decision_falls_back_to_text_on_screen():
    assert annotate.decide(Picker("box", confidence=0.3), "The Save button is ready.", ANCHOR) == "text"
    assert annotate.decide(Broken(), "The Save button is ready.", ANCHOR) == "text"


def test_a_box_is_drawn_around_the_anchor_with_a_short_label_plus_the_caption():
    board = Board()
    used = annotate.place(board, "box", "The Save button is ready.", ANCHOR)
    assert used == "box"
    shape, geom, label, _color = board.ops[0]
    assert shape == "box" and geom == {"x": 200, "y": 230, "w": 200, "h": 60}
    assert label == "The Save button is ready."
    assert board.ops[1] == ("say", "The Save button is ready.")  # the full reply still reads on screen


def test_an_arrow_points_at_the_centre_from_above():
    board = Board()
    assert annotate.place(board, "arrow", "Click Save.", ANCHOR) == "arrow"
    shape, geom, label, _ = board.ops[0]
    assert shape == "arrow" and geom == {"x": 200, "y": 110, "x2": 200, "y2": 230} and label == "Click Save."


def test_text_style_draws_no_shape():
    board = Board()
    assert annotate.place(board, "text", "All done.", ANCHOR) == "text"
    assert board.ops == [("say", "All done.")]


def test_none_style_draws_nothing_so_the_bar_prints_it():
    board = Board()
    assert annotate.place(board, "none", "1. open Chroma\n2. click Save\n3. export", ANCHOR) == "none"
    assert board.ops == []


def test_the_engine_responds_with_an_annotation_and_marks_it_in_the_finished_event():
    from jevdive.config import Config
    from jevdive.engine import Engine

    events = []
    engine = Engine(Config(provider="openai", model="m", api_key="sk-test"), events.append, lambda e: None)
    board = Board()
    engine.overlay = board
    engine.answer_anchor = lambda answer: ANCHOR
    engine.decision_provider = lambda: Picker("box")
    style = engine.respond("The Save button is ready.")
    assert style == "box"
    finished = [e for e in events if e.get("type") == "finished"][-1]
    assert finished["answer"] == "The Save button is ready." and finished["annotation"] == "box"
    assert board.ops[0][0] == "box"


def test_annotation_off_prints_in_the_bar_as_before():
    from jevdive.config import Config
    from jevdive.engine import Engine

    events = []
    engine = Engine(Config(provider="openai", model="m", api_key="sk-test", annotate_answers=False),
                    events.append, lambda e: None)
    engine.overlay = Board()
    engine.answer_anchor = lambda answer: ANCHOR
    engine.decision_provider = lambda: Picker("box")
    assert engine.respond("The Save button is ready.") == "none"
    assert events[-1]["annotation"] == "none"
