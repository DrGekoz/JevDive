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

_RISKY_WORDS = ("rm -rf", "del /", "format ", "drop table", "shutdown", "mkfs")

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
        text = str(args.get("text", "")).lower()
        return any(w in text for w in _RISKY_WORDS)
    return False


def describe(name: str, args: dict, control: str | None = None) -> str:
    shown = {k: v for k, v in args.items() if k not in ("sensitive", "reason")}
    reason = args.get("reason")
    text = f"{name}({', '.join(f'{k}={v!r}' for k, v in shown.items())})"
    if control:
        text += f" on {control}"
    return f"{text} — {reason}" if reason else text
