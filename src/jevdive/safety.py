"""Which actions need the user's review before they run.

JevDive pauses for review before actions like sending a message or deleting
files. We do the same: the model flags actions as `sensitive`, and a small set
of rules catch the obvious cases even when it forgets.
"""

from __future__ import annotations

import re

from jevdive.actions import normalize_keys

ACTION_TOOLS = {"press", "click", "double_click", "right_click", "drag", "type_text", "press_keys", "scroll", "open"}

_RISKY_COMBOS = [
    {"shift", "delete"},
    {"alt", "f4"},
    {"command", "q"},
    {"command", "backspace"},
    {"command", "delete"},
    {"ctrl", "shift", "delete"},
]

_RISKY_OPEN_SUFFIXES = (".exe", ".msi", ".bat", ".cmd", ".ps1", ".sh", ".command", ".app", ".scr", ".vbs")

# A typed *command* that destroys something, not prose that happens to contain the words:
# "a 16:9 format for a game asset" is text to type, "format c:" is a wiped disk.
_RISKY_TYPED = re.compile(
    r"^\s*(?:sudo\s+)?(?:"
    r"rm\s+-[a-z]*[rf]|rm\s+/"
    r"|del\s+/[a-z]|del\s+\*"
    r"|format\s+/?[a-z]:|format\s+/"
    r"|drop\s+table\s+\w|delete\s+from\s+\w+\s+where|truncate\s+table\s+\w"
    r"|shutdown\s+/[a-z]|mkfs|diskpart|dd\s+if=|:\(\)\s*\{"
    r")", re.I)

# A control with one of these words in its name sends, pays, deletes or is otherwise hard to undo.
_RISKY_CONTROL = re.compile(r"\b(?:send|delete|remove|erase|discard|pay|buy|purchase|order|checkout|submit|post|publish|"
                            r"transfer|uninstall|reset|sign out|log out)\b", re.I)


def risky_control(control: str) -> bool:
    return bool(_RISKY_CONTROL.search(control))


def is_action(name: str) -> bool:
    return name in ACTION_TOOLS


def needs_review(name: str, args: dict, confirm_all: bool = False, control: str | None = None) -> bool:
    """`control` names the listed control the action is on, such as 'button "Send"'."""
    if not is_action(name):
        return False
    if confirm_all or args.get("sensitive"):
        return True
    if name == "press" and control and risky_control(control):
        return True
    if name == "press_keys":
        keys = set(normalize_keys(list(args.get("keys", []))))
        return any(combo <= keys for combo in _RISKY_COMBOS)
    if name == "open":
        return str(args.get("target", "")).lower().endswith(_RISKY_OPEN_SUFFIXES)
    if name == "type_text":
        return bool(_RISKY_TYPED.match(str(args.get("text", "")))
                    or any(_RISKY_TYPED.match(line) for line in str(args.get("text", "")).splitlines()[1:]))
    return False


_SHOWN_LIMIT = 100  # a typed prompt is thousands of characters; the bar shows a line of it


def _shown(value: object) -> str:
    if not isinstance(value, str) or len(value) <= _SHOWN_LIMIT:
        return repr(value)
    return f"{value[: _SHOWN_LIMIT - 1]!r}… ({len(value)} chars)"


def describe(name: str, args: dict, control: str | None = None) -> str:
    shown = {k: v for k, v in args.items() if k not in ("sensitive", "reason")}
    reason = args.get("reason")
    text = f"{name}({', '.join(f'{k}={_shown(v)}' for k, v in shown.items())})"
    if control:
        text += f" on {control}"
    return f"{text} — {reason}" if reason else text
