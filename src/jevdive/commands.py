"""Everyday commands that need no model: "make it bigger", "scroll down", "write who are you".

Each one is a fixed list of key presses, typing or scrolling, so it runs at once
instead of waiting seconds for a model turn. Anything that doesn't match a
command exactly goes to the model as usual.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, replace

Step = tuple  # ("press", [keys]) | ("type", text) | ("scroll", clicks, + is up)

SCROLL = 5
SCROLL_A_LOT = 15
VOLUME_STEPS = 5  # each volume key press moves it about 2%

POLITE = re.compile(r"^(?:please|can you|could you|would you|ok(?:ay)?|now|and|then)[\s,]+", re.I)
TRAILING = re.compile(r",?\s(?:please|for me|now)$", re.I)
MAX_COMMAND = 200  # longer than any command; also keeps the matching cheap
OBJECT = r"(?:\s+(?:it|this|that|the (?:page|text|file|window|tab|screen|document)))?"


@dataclass(frozen=True)
class Command:
    done: str  # what to tell the user afterwards
    steps: list[Step]


def _keys(*keys: str) -> list[Step]:
    return [("press", list(keys))]


# (phrase, what was done, steps); phrases are matched against the whole sentence.
TABLE: list[tuple[str, str, list[Step]]] = [
    (rf"(?:zoom in|make{OBJECT} (?:bigger|larger)|bigger|enlarge{OBJECT})", "Zoomed in.", _keys("ctrl", "add")),
    (rf"(?:zoom out|make{OBJECT} smaller|smaller)", "Zoomed out.", _keys("ctrl", "subtract")),
    (r"(?:reset (?:the )?zoom|normal size|actual size)", "Zoom reset.", _keys("ctrl", "0")),
    (r"scroll (?:down )?a lot|scroll way down", "Scrolled down.", [("scroll", -SCROLL_A_LOT)]),
    (r"scroll up a lot|scroll way up", "Scrolled up.", [("scroll", SCROLL_A_LOT)]),
    (r"scroll(?: down)?|down a bit", "Scrolled down.", [("scroll", -SCROLL)]),
    (r"scroll up|up a bit", "Scrolled up.", [("scroll", SCROLL)]),
    (r"(?:scroll |go )?(?:to )?the top", "At the top.", _keys("ctrl", "home")),
    (r"(?:scroll |go )?(?:to )?the bottom", "At the bottom.", _keys("ctrl", "end")),
    (r"(?:open )?find(?: on| in)?(?: the| this)? page|find|open find|find bar|search this page", "Opened find.", _keys("ctrl", "f")),
    (r"print", "Opened the print dialog.", _keys("ctrl", "p")),
    (r"(?:toggle )?full ?screen", "Toggled full screen.", _keys("f11")),
    (r"(?:go to (?:the )?)?address bar", "Focused the address bar.", _keys("ctrl", "l")),
    (r"page down", "Paged down.", _keys("pagedown")),
    (r"page up", "Paged up.", _keys("pageup")),
    (r"go back|back", "Went back.", _keys("alt", "left")),
    (r"go forward|forward", "Went forward.", _keys("alt", "right")),
    (r"(?:open )?(?:a )?new tab", "Opened a new tab.", _keys("ctrl", "t")),
    (r"close (?:the |this )?tab", "Closed the tab.", _keys("ctrl", "w")),
    (r"(?:go to )?(?:the )?next tab", "Next tab.", _keys("ctrl", "tab")),
    (r"(?:go to )?(?:the )?previous tab|last tab", "Previous tab.", _keys("ctrl", "shift", "tab")),
    (r"reopen (?:the )?(?:closed )?tab", "Reopened the tab.", _keys("ctrl", "shift", "t")),
    (r"(?:open )?(?:a )?new window", "Opened a new window.", _keys("ctrl", "n")),
    (r"(?:refresh|reload)(?: the page| it| this)?", "Reloaded.", _keys("f5")),
    (rf"copy{OBJECT}", "Copied.", _keys("ctrl", "c")),
    (rf"paste{OBJECT}", "Pasted.", _keys("ctrl", "v")),
    (rf"cut{OBJECT}", "Cut.", _keys("ctrl", "x")),
    (rf"undo{OBJECT}", "Undone.", _keys("ctrl", "z")),
    (rf"redo{OBJECT}", "Redone.", _keys("ctrl", "y")),
    (r"select all|select everything", "Selected everything.", _keys("ctrl", "a")),
    (rf"save{OBJECT}", "Saved.", _keys("ctrl", "s")),
    (r"bold", "Toggled bold.", _keys("ctrl", "b")),
    (r"italic", "Toggled italic.", _keys("ctrl", "i")),
    (r"underline", "Toggled underline.", _keys("ctrl", "u")),
    (r"(?:hit |press )?(enter|escape|tab|space|delete|backspace|home|end)(?: key)?", "Pressed {0}.", []),
    (rf"minimi[sz]e{OBJECT}", "Minimized.", _keys("win", "down")),
    (rf"maximi[sz]e{OBJECT}", "Maximized.", _keys("win", "up")),
    (r"show (?:me )?(?:the )?desktop", "Showing the desktop.", _keys("win", "d")),
    (r"switch (?:windows?|apps?)", "Switched windows.", _keys("alt", "tab")),
    (r"close (?:this |the )?window", "Closed the window.", _keys("alt", "f4")),
    (r"(?:turn )?(?:the )?volume up|louder", "Volume up.", _keys("volumeup") * VOLUME_STEPS),
    (r"(?:turn )?(?:the )?volume down|quieter", "Volume down.", _keys("volumedown") * VOLUME_STEPS),
    (r"mute|unmute", "Toggled mute.", _keys("volumemute")),
]

# "Again" right after one of these does it once more: moving through a page, a zoom, the volume, tabs.
AGAIN_PRESSES = {("ctrl", "add"), ("ctrl", "subtract"), ("volumeup",), ("volumedown",), ("pagedown",), ("pageup",),
                 ("ctrl", "tab"), ("ctrl", "shift", "tab")}
AGAIN_SECONDS = 15.0
AGAIN = re.compile(r"^(?:again|once more|one more time|more|keep (?:going|scrolling)|scroll more|(?:a )?(?:little|bit) more"
                   r"|a little|a bit more)$", re.I)
LITTLE = re.compile(r"little|bit", re.I)

COMPILED = [(re.compile(rf"^(?:{phrase})$", re.I), done, steps) for phrase, done, steps in TABLE]
TYPE_RE = re.compile(r"^(?:type|write)\s*:?\s+(?P<text>.+)$", re.I | re.S)
NOT_DICTATION = re.compile(r"^(?:an?|the|my|me|some|up|down|out|about)\b", re.I)  # "write an email": a task


def _clean(text: str) -> str:
    text = text.strip()
    while True:
        stripped = POLITE.sub("", text)
        if stripped == text:
            break
        text = stripped
    return text


def parse(text: str) -> Command | None:
    said = _clean(text)
    if not said or len(said) > MAX_COMMAND:
        return None
    typed = TYPE_RE.match(said)
    if typed:
        words = typed["text"].strip()
        words = words[:-1] if words.endswith(".") else words  # speech-to-text adds a full stop
        if words and not NOT_DICTATION.match(words):
            return Command(f"Typed “{words}”.", [("type", words)])
        return None
    said = TRAILING.sub("", said.rstrip(" .,!?"))
    for pattern, done, steps in COMPILED:
        match = pattern.match(said)
        if match:
            if not steps:  # a key named in the sentence
                key = match.group(1).lower()
                return Command(done.format(key), [("press", [key])])
            return Command(done, list(steps))
    return None


def _repeatable(command: Command) -> bool:
    return all(step[0] == "scroll" or (step[0] == "press" and tuple(step[1]) in AGAIN_PRESSES) for step in command.steps)


class Recall:
    """Parses commands and remembers the last one, so "again" or "a little more" repeats it."""

    def __init__(self) -> None:
        self.last: Command | None = None
        self.at = -math.inf

    def parse(self, text: str, now: float) -> Command | None:
        said = TRAILING.sub("", _clean(text).rstrip(" .,!?"))
        if AGAIN.match(said):
            if self.last is None or now - self.at > AGAIN_SECONDS:
                return None  # nothing to repeat: the model works out what "more" means
            self.at = now  # the command said in full stays the one repeated: "a little more" twice is two halves
            if not LITTLE.search(said):
                return self.last
            return replace(self.last, steps=[("scroll", round(s[1] / 2)) if s[0] == "scroll" else s
                                             for s in self.last.steps])  # a key press can't be halved
        command = parse(text)
        if command is not None and _repeatable(command):
            self.last, self.at = command, now
        return command


def run(command: Command, executor) -> None:
    for step in command.steps:
        kind = step[0]
        if kind == "press":
            executor.press(step[1])
        elif kind == "type":
            executor.type_text(step[1])
        elif kind == "scroll":
            executor.scroll(step[1])
