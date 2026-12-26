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


def test_more_than_a_hundred_actions_need_no_model():
    """The table is the promise: 100+ everyday actions run with no model call at all."""
    from jevdive.commands import ACTIONS, DYNAMIC_ACTIONS, count

    ids = [a.id for a in ACTIONS]
    assert len(ids) == len(set(ids)), "every action has its own id"
    assert count() >= 100
    assert len(ACTIONS) >= 90 and len(DYNAMIC_ACTIONS) >= 8
    for action in ACTIONS:  # each one compiles and matches something
        assert action.phrase and action.done


@pytest.mark.parametrize("said, steps", [
    ("new tab", [("press", ["ctrl", "t"])]),
    ("reopen the closed tab", [("press", ["ctrl", "shift", "t"])]),
    ("next tab", [("press", ["ctrl", "tab"])]),
    ("incognito window", [("press", ["ctrl", "shift", "n"])]),
    ("open dev tools", [("press", ["f12"])]),
    ("bookmark this page", [("press", ["ctrl", "d"])]),
    ("show my history", [("press", ["ctrl", "h"])]),
    ("hard refresh", [("press", ["ctrl", "f5"])]),
    ("snap the window left", [("press", ["win", "left"])]),
    ("task view", [("press", ["win", "tab"])]),
    ("lock the computer", [("press", ["win", "l"])]),
    ("open task manager", [("press", ["ctrl", "shift", "esc"])]),
    ("take a screenshot", [("press", ["win", "shift", "s"])]),
    ("clipboard history", [("press", ["win", "v"])]),
    ("new virtual desktop", [("press", ["win", "ctrl", "d"])]),
    ("next track", [("press", ["nexttrack"])]),
    ("play pause", [("press", ["playpause"])]),
    ("save as", [("press", ["ctrl", "shift", "s"])]),
    ("replace", [("press", ["ctrl", "h"])]),
    ("find next", [("press", ["f3"])]),
    ("go to line", [("press", ["ctrl", "g"])]),
    ("rename", [("press", ["f2"])]),
    ("duplicate the line", [("press", ["ctrl", "d"])]),
    ("comment", [("press", ["ctrl", "/"])]),
    ("new folder", [("press", ["ctrl", "shift", "n"])]),
    ("delete the last word", [("press", ["ctrl", "backspace"])]),
    ("delete the line", [("press", ["home"]), ("press", ["shift", "end"]), ("press", ["delete"])]),
    ("press 7", [("press", ["7"])]),
    ("press the space bar", [("press", ["space"])]),
])
def test_the_wider_table_runs_without_a_model(said, steps):
    command = parse(said)
    assert command is not None and command.steps == steps


@pytest.mark.parametrize("said, target", [
    ("open bluetooth settings", "ms-settings:bluetooth"),
    ("open display settings", "ms-settings:display"),
    ("check for updates", "ms-settings:windowsupdate"),
    ("open the downloads folder", "%USERPROFILE%\\Downloads"),
    ("open control panel", "control.exe"),
])
def test_settings_pages_and_folders_open_without_a_model(said, target):
    command = parse(said)
    assert command is not None and command.steps == [("start", target)]


@pytest.mark.parametrize("said", [
    "open chrome and search for cats",
    "open notepad and save the file",
    "make the title bigger in my slides",
    "write an email to Sam about Friday",
    "what's on my screen",
])
def test_a_sentence_with_a_part_the_table_does_not_know_stays_a_task(said):
    assert parse(said) is None


def test_two_everyday_commands_in_one_breath_are_two_commands():
    from jevdive.commands import sequence

    assert sequence("open notepad and type hello") == ["open notepad", "type hello"]
    assert sequence("copy and paste") == ["copy", "paste"]
    assert sequence("scroll down then page up") == ["scroll down", "page up"]
    assert sequence("open chrome") is None  # one command is not a sequence
    assert sequence("make the title bigger in my slides") is None


@pytest.mark.parametrize("said, expected", [
    ("what is 84 times 36", "84 times 36 is 3,024."),
    ("what's 2 plus 2", "2 plus 2 is 4."),
    ("how much is 100 divided by 4", "100 divided by 4 is 25."),
    ("what is 5 squared", "5 squared is 25."),
    ("what is 10 percent of 50", "10% of 50 is 5."),
    ("convert 10 km to miles", "10 km is 6.214 miles."),
    ("convert 100 f to c", "100 f is 37.78 c."),
])
def test_sums_and_conversions_are_answered_with_no_model(said, expected):
    from jevdive.commands import answer

    result = answer(said)
    assert result is not None and result.done == expected and result.steps == []


def test_a_question_that_is_not_a_sum_is_left_to_the_model():
    from jevdive.commands import answer

    assert answer("what is the capital of france") is None
    assert answer("what is 7") is None
    assert answer("what is on my screen") is None


def test_the_time_and_the_date_are_answered_with_no_model():
    from jevdive.commands import answer

    assert "It's " in answer("what time is it").done
    assert "It's " in answer("what day is it").done


@pytest.mark.parametrize("said, steps", [
    ("hey Jev, could you open a new tab real quick", [("press", ["ctrl", "t"])]),
    ("shut the tab", [("press", ["ctrl", "w"])]),
    ("hit enter twice", [("press", ["enter"]), ("press", ["enter"])]),
    ("scroll down 3 times", [("scroll", -5), ("scroll", -5), ("scroll", -5)]),
    ("turn the volume up", [("press", ["volumeup"])] * 5),
    ("raise the volume", [("press", ["volumeup"])] * 5),
    ("lower the volume", [("press", ["volumedown"])] * 5),
    ("silence it", [("press", ["volumemute"])]),
    ("reveal the desktop", [("press", ["win", "d"])]),
    ("remove the last word", [("press", ["ctrl", "backspace"])]),
    ("paste without formatting", [("press", ["ctrl", "shift", "v"])]),
    ("cancel that", [("press", ["esc"])]),
    ("maximise the window", [("press", ["win", "up"])]),
    ("make a new tab", [("press", ["ctrl", "t"])]),
    ("press the space bar twice", [("press", ["space"]), ("press", ["space"])]),
])
def test_one_action_answers_many_ways_of_saying_it(said, steps):
    """Filler words, verb synonyms and a spoken count all land on the same modelless action."""
    command = parse(said)
    assert command is not None and command.steps == steps


@pytest.mark.parametrize("said", [
    "write an email to Sam about Friday",
    "make the title bigger in my slides",
    "open chrome and search for cats",
    "write a poem twice",
])
def test_synonyms_do_not_make_a_task_into_a_command(said):
    assert parse(said) is None


@pytest.mark.parametrize("said, idea", [
    ("engineer a prompt for a login form", "a login form"),
    ("write me a prompt for a todo app in react", "a todo app in react"),
    ("improve this prompt: make the button blue", "make the button blue"),
    ("prompt: build a snake game", "build a snake game"),
    ("pe: a cron job that deletes temp files", "a cron job that deletes temp files"),
    ("Prompt engineer - migrate the database", "migrate the database"),
])
def test_prompt_engineering_picks_the_idea_out_of_the_sentence(said, idea):
    from jevdive.commands import prompt_request

    assert prompt_request(said) == idea


@pytest.mark.parametrize("said", [
    "prompt",
    "what is a prompt",
    "write an email to Sam",
    "prompt: ",
])
def test_a_sentence_that_is_not_a_prompt_request_stays_a_task(said):
    from jevdive.commands import prompt_request

    assert prompt_request(said) is None
