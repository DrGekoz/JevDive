"""Route typed and spoken requests through the same conservative action catalogue."""

from __future__ import annotations

import difflib
import re

from jevdive import apps, commands
from jevdive.decision import catalogue


def _normal(text: str) -> str:
    return re.sub(r"\s+", " ", commands._canon(commands._clean(text)).lower()).strip(" .,!?")


def _action_id(command: commands.Command) -> str | None:
    return next((a.id for a in commands.ACTIONS if a.done == command.done and a.steps == command.steps), None)


def _phrases(action: commands.Action) -> set[str]:
    # Keep individual regex alternatives as well as the human-readable identifier.
    pattern = re.sub(r"\\[AbBZzdswDSW]", " ", action.phrase)
    pattern = re.sub(r"\(\?:|[()\[\]{}?*+^$]", " ", pattern)
    parts = re.split(r"\|", pattern)
    return {_normal(p.replace(".", " ")) for p in [action.id, action.done, *parts] if _normal(p)}


def _score(text: str, phrase: str) -> float:
    return difflib.SequenceMatcher(None, text, phrase).ratio()


# Step kinds that land on whatever window or field is in front. Anything containing one of
# these needs a target chosen first (the decision model picks the window and the field), so
# the modelless table must not run it.
TARGET_STEPS = {"type", "paste", "click", "fill", "set", "select"}

# The cua-driver capability each modelless step kind stands for. A kind with no row here, or a
# tool the catalogue says the modelless table may not run, never runs without a decision model:
# a new step kind added to the commands table cannot slip past this gate.
STEP_TOOLS = {"press": "press_key", "start": "launch_app", "scroll": "scroll"}


def target_free(steps) -> bool:
    """True when nothing in the action depends on which window or text field is focused."""
    for step in steps or ():
        if not step:
            continue
        if step[0] in TARGET_STEPS:
            return False
        tool = STEP_TOOLS.get(step[0])
        if tool is None or not catalogue.BY_TOOL[tool].modelless:
            return False
    return True


def classify(text: str, cfg) -> dict:
    """Return a route and only IDs from the fixed action table; never generate arguments."""
    result = {"kind": "decision", "text": text, "action_id": None, "target": None,
              "score": 0.0, "margin": 0.0, "candidates": []}
    if (idea := commands.prompt_request(text)) is not None:
        return {**result, "kind": "prompt", "idea": idea}
    fact = commands.screen_facts(text)
    if fact is not None:
        # A read-only fact from the catalogue's modelless read tools: no model, no action.
        return {**result, "kind": "table", "answer": fact, "score": 1.0, "margin": 1.0}
    if (chat := commands.chat_request(text)) is not None:
        return {**result, "kind": "chat", "text": chat}
    clean = commands._clean(text)
    if (opened := apps.quick_open(clean)) is not None:
        return {**result, "kind": "table", "target": opened[0], "open_app": True, "score": 1.0, "margin": 1.0}
    command = commands.parse_or_answer(clean)
    if command is None and re.fullmatch(r"scroll\s+(?:down|up)\s+a\s+(?:bit|little)", _normal(clean)):
        command = commands.parse(" ".join(_normal(clean).split()[:2]))
    if command is not None:
        if not target_free(command.steps):
            # "type hello", "search elon musk": a text field has to be chosen first.
            return {**result, "kind": "decision", "command": command, "action_id": None,
                    "best_action_id": _action_id(command), "needs_target": True, "hint": command.done,
                    "score": 1.0, "margin": 1.0}
        return {**result, "kind": "table", "command": command, "action_id": _action_id(command), "score": 1.0, "margin": 1.0}

    names = {_normal(p.stem): p.stem for p in apps._start_menu() if "uninstall" not in p.stem.lower()}

    def app_name(said_name: str) -> str | None:
        # "opera gx" is the start of the Start-menu shortcut "Opera GX Browser".
        if said_name in names:
            return said_name
        return next((key for key in names if key.startswith(said_name + " ") or said_name.startswith(key + " ")), None)

    said = _normal(clean)
    target = None
    match = re.search(r"\s+(?:in|on|into)\s+(?:the\s+)?(.+)$", said)
    if match and app_name(match.group(1)):
        target = match.group(1)  # the words the user said: they search the window title too
        said = said[:match.start()].strip()
    if not said or len(said) > commands.MAX_COMMAND:
        return result
    ranked = []
    exact = commands.parse(said) if target else None
    exact_id = _action_id(exact) if exact is not None else None
    for action in commands.ACTIONS:
        # A bare Tab keystroke is not a request to create a tab.
        if action.steps == [("press", ["tab"])] and said not in ("tab", "indent"):
            continue
        # Exact table parsing after target removal retains the table's unambiguous meaning.
        direct = exact_id == action.id
        score = 1.0 if direct else max((_score(said, phrase) for phrase in _phrases(action)), default=0.0)
        ranked.append((score, action.id, None))
    # App names participate in ranking but are never returned as invented action IDs.
    for name in names:
        ranked.append((max(_score(said, verb + " " + name) for verb in ("open", "launch", "start")), None, names[name]))
    ranked.sort(key=lambda row: row[0], reverse=True)
    top, action_id, app_name = ranked[0] if ranked else (0.0, None, None)
    second = ranked[1][0] if len(ranked) > 1 else 0.0
    candidates = [aid for score, aid, _ in ranked if aid and score >= 0.45][:24]
    # Never infer the bare Tab key from a longer phrase.
    if said != "tab":
        candidates = [aid for aid in candidates if aid != "key.tab"]
        if action_id == "key.tab":
            action_id = None
    margin = top - second
    matched = next((a for a in commands.ACTIONS if a.id == action_id), None)
    hint = matched.done if matched is not None else None
    if app_name and top >= 0.90 and margin >= 0.10 and apps.quick_open("open " + app_name):
        return {**result, "kind": "table", "target": app_name, "open_app": True,
                "score": top, "margin": margin, "candidates": candidates, "best_action_id": None, "hint": hint}
    sure = matched is not None and top >= 0.90 and margin >= 0.10
    if matched is not None and not target_free(matched.steps):
        # A sure match whose action needs a focused window or field: the decision loop takes it.
        return {**result, "kind": "decision", "target": target, "action_id": None,
                "best_action_id": matched.id if sure else None, "needs_target": True, "hint": hint if sure else None,
                "score": top, "margin": margin, "candidates": candidates}
    kind = "table" if sure else ("fuzzy" if candidates else "decision")
    return {**result, "kind": kind, "target": target, "action_id": action_id if kind == "table" else None,
            "best_action_id": action_id, "hint": hint, "score": top, "margin": margin, "candidates": candidates}
