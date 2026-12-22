import pytest

from jevdive.commands import Recall, parse


@pytest.mark.parametrize("said, steps", [
    ("Make it bigger.", [("press", ["ctrl", "add"])]),
    ("zoom out", [("press", ["ctrl", "subtract"])]),
    ("Scroll down.", [("scroll", -5)]),
    ("scroll up a lot", [("scroll", 15)]),
    ("Go back.", [("press", ["alt", "left"])]),
    ("Open a new tab, please.", [("press", ["ctrl", "t"])]),
    ("close the tab", [("press", ["ctrl", "w"])]),
    ("Press enter.", [("press", ["enter"])]),
    ("Undo that.", [("press", ["ctrl", "z"])]),
    ("Can you save it?", [("press", ["ctrl", "s"])]),
    ("Volume up.", [("press", ["volumeup"])] * 5),
    ("Show the desktop.", [("press", ["win", "d"])]),
    ("find on this page", [("press", ["ctrl", "f"])]),
    ("Find.", [("press", ["ctrl", "f"])]),
    ("Search this page.", [("press", ["ctrl", "f"])]),
    ("Print, please.", [("press", ["ctrl", "p"])]),
    ("Full screen.", [("press", ["f11"])]),
    ("Toggle fullscreen.", [("press", ["f11"])]),
    ("Address bar.", [("press", ["ctrl", "l"])]),
    ("Go to the address bar.", [("press", ["ctrl", "l"])]),
    ("Bold.", [("press", ["ctrl", "b"])]),
    ("Italic.", [("press", ["ctrl", "i"])]),
    ("Underline.", [("press", ["ctrl", "u"])]),
])
def test_everyday_commands_need_no_model(said, steps):
    command = parse(said)
    assert command is not None and command.steps == steps


@pytest.mark.parametrize("said, typed", [
    ("Write who are you.", "who are you"),
    ("type Hello World", "Hello World"),
    ("Type: see you at 5?", "see you at 5?"),
])
def test_write_and_type_put_the_words_where_the_cursor_is(said, typed):
    assert parse(said).steps == [("type", typed)]


@pytest.mark.parametrize("said", [
    "write an email to Sam about Friday",
    "write me a poem",
    "make the title bigger in my slides",
    "open chrome and search for cats",
    "find me a flight to Paris",
    "search this page for the invoice",
    "print the second page",
    "full screen the video on the second monitor",
    "go to the address bar and type example.com",
    "bold the heading",
    "what's on my screen",
    "",
])
def test_anything_more_goes_to_the_model(said):
    assert parse(said) is None


def test_again_repeats_the_last_scroll():
    recall = Recall()
    recall.parse("scroll down", now=0)
    assert recall.parse("Again.", now=3).steps == [("scroll", -5)]
    assert recall.parse("a little more", now=5).steps == [("scroll", -2)]  # half of it
    assert recall.parse("keep going", now=8).steps == [("scroll", -5)]  # still the whole scroll


def test_again_needs_something_recent_and_harmless_to_repeat():
    recall = Recall()
    assert recall.parse("again", now=0) is None  # nothing said yet
    recall.parse("zoom in", now=0)
    assert recall.parse("again", now=20) is None  # too long ago
    recall.parse("close the tab", now=30)
    assert recall.parse("again", now=31) is None  # closing is not repeated on one word
