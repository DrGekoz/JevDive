"""Deterministic, scoped argument binding for the pinned CUA catalogue."""
from __future__ import annotations

import ntpath
import posixpath
import re
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Mapping
from urllib.parse import urlsplit

from . import catalogue
from .native import NativeControl, NativeObservation, eligible_controls
from .native_roles import Platform
from .text_entry import text_entries

CAP = 8
FALLBACK = ("get_window_state", "get_desktop_state", "get_screen_size", "list_windows",
            "list_apps", "clipboard_read", "get_cursor_position")
BROWSER_TARGETED = frozenset({"browser_dialog", "browser_motion_policy", "browser_click", "browser_pointer",
                              "browser_navigate", "browser_type", "browser_select", "browser_download",
                              "browser_set_input_files"})
CAPTURE_DEPENDENT = frozenset({"zoom", "parse_visual_regions"})


@dataclass(frozen=True)
class Rule:
    aliases: tuple[str, ...] = ()
    summary: str = ""


RULES = {
    "get_window_state": Rule(("window state", "look at the window"), "Inspect the current window"),
    "get_desktop_state": Rule(("what's on the screen", "what is on the screen", "desktop"), "Inspect the desktop"),
    "get_screen_size": Rule(("screen size", "screen resolution"), "Read the screen size"),
    "get_cursor_position": Rule(("cursor position", "where is the cursor"), "Read the cursor position"),
    "list_windows": Rule(("windows open", "open windows", "list windows"), "List open windows"),
    "list_apps": Rule(("apps installed", "installed apps", "apps", "installed"), "List installed apps"),
    "zoom": Rule(("zoom",), "Inspect the specified screenshot rectangle"),
    "parse_visual_regions": Rule(("visual regions", "parse visual regions"), "Identify regions in the current capture"),
    "verify_state": Rule(("verify",), "Check the specified window or element predicate"),
    "get_guide": Rule(("guide",), "Read the specified CUA guide topic"),
    "check_permissions": Rule(("check permissions",), "Inspect CUA permissions without prompting"),
    "click": Rule(("click",), "Click the named control"),
    "double_click": Rule(("double click",), "Double click the named control"),
    "right_click": Rule(("right click",), "Right click the named control"),
    "type_text": Rule(("type", "enter text"), "Type the specified literal text in the named field"),
    "set_value": Rule(("set the value", "set value", "fill in"), "Set the named field to the specified value"),
    "press_key": Rule(("press", "hit"), "Press the specified key in the current window"),
    "hotkey": Rule(("hotkey", "shortcut"), "Press the specified shortcut in the current window"),
    "scroll": Rule(("scroll",), "Scroll the current window as specified"),
    "drag": Rule(("drag",), "Drag between the specified window points"),
    "invoke_menu": Rule(("menu",), "Invoke the specified menu path"),
    "bring_to_front": Rule(("bring to front", "bring this window to the front", "show this window"), "Bring the current window to the front"),
    "launch_app": Rule(("launch", "start app", "open app"), "Launch the named app"),
    "kill_app": Rule(("close current app", "close this app", "kill current app", "kill this app"), "Terminate the process owning the current window"),
    "set_window_frame": Rule(("move the window", "resize", "window frame"), "Set the current window rectangle"),
    "clipboard_read": Rule(("clipboard", "paste"), "Inspect clipboard contents without pasting"),
    "clipboard_write": Rule(("clipboard", "copy"), "Replace the clipboard with the specified text"),
    "browser_set_input_files": Rule(("upload file", "attach file", "set input files"), "Attach the specified local files to the observed browser input"),
    "browser_download": Rule(("download",), "Download through the observed page link to the specified directory"),
    "browser_prepare": Rule(("prepare browser", "connect browser", "attach browser"), "Ask CUA to prepare the current browser without launching another"),
    "get_browser_state": Rule(("browser state", "what does the page say", "go to", "navigate"), "Inspect the browser tab in the current window"),
    "browser_navigate": Rule(("navigate", "go to", "open url"), "Navigate the observed browser tab"),
    "browser_click": Rule(("browser click", "click on the page"), "Click the named control on the observed page"),
    "browser_pointer": Rule(("hover", "browser pointer", "right click", "double click", "drag", "scroll"), "Use the specified pointer action on the observed page"),
    "browser_type": Rule(("browser type", "type on the page"), "Type the specified text into the named page field"),
    "browser_select": Rule(("browser select", "select on the page"), "Select the specified value on the observed page"),
    "browser_dialog": Rule(("browser dialog", "accept dialog", "dismiss dialog", "inspect dialog"), "Use the specified action on the observed tab's dialog"),
    "browser_motion_policy": Rule(("motion policy", "reduce motion", "default motion"), "Set the specified motion policy on the observed tab"),
    "page": Rule(("what does the page say", "read the page", "page text", "query dom"), "Read text or an explicit selector from the current page"),
}


def freeze(value: Any) -> Any:
    if isinstance(value, Mapping):
        return MappingProxyType({key: freeze(item) for key, item in value.items()})
    if isinstance(value, (tuple, list)):
        return tuple(freeze(item) for item in value)
    return value


def wire(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: wire(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [wire(item) for item in value]
    return value


def words(text: str) -> tuple[str, ...]:
    return tuple(re.findall(r"[^\W_]+", text.casefold()))


def has(goal: str, phrase: str) -> bool:
    tokens = words(phrase)
    return bool(tokens) and f" {' '.join(tokens)} " in f" {' '.join(words(goal))} "


def relevance(goal: str, tool: str) -> int:
    aliases = [4 + len(words(alias)) for alias in RULES[tool].aliases if has(goal, alias)]
    tokens = set(tool.split("_")) - {"get", "set", "window", "browser", "to", "the", "state"}
    goal_words = set(words(re.sub(r"https?://\S+", "", goal)))
    return max(aliases, default=0) + len(goal_words & tokens)


def literal(text: Any) -> str | None:
    return text if isinstance(text, str) and text.strip() and len(text) <= 16000 and "\x00" not in text else None


def tail(text: str, expression: str) -> str | None:
    match = re.search(expression + r"\s+(.+?)\s*$", text, re.I | re.S)
    if not match:
        return None
    found = match[1]
    return literal(found[1:-1] if len(found) >= 2 and found[0] == found[-1] and found[0] in "\"'" else found)


def field_write(goal: str, tool: str) -> tuple[str, str] | None:
    # Separate the literal payload and field name first. Never match a target
    # label against the payload itself, or accidentally type the instruction.
    if tool in {"type_text", "browser_type"}:
        match = re.fullmatch(r"\s*(?:please\s+)?(?:browser\s+)?(?:type|enter text)\s+([\"'])(.*?)\1\s+into\s+(.+?)\s*", goal, re.I | re.S)
        if match:
            label, value = match[3], match[2]
        else:
            match = re.fullmatch(r"\s*(?:please\s+)?(?:browser\s+)?(?:type|enter text)(?:\s+into)?\s+(.+?)(?::\s*|\s+with text\s+)(.+?)\s*", goal, re.I | re.S)
            if not match:
                return None
            label, value = match[1], match[2]
    else:
        match = re.fullmatch(r"\s*(?:please\s+)?(?:set(?: the)? value(?: of)?|fill in|browser select|select on the page)\s+(.+?)\s+(?:to|with)\s+(.+?)\s*", goal, re.I | re.S)
        if not match:
            return None
        label, value = match[1], match[2]
    label = label.strip(" \"'")
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1]
    return (label, value) if literal(label) and literal(value) else None


def url(goal: str) -> str | None:
    raw = tail(goal, r"\b(?:navigate(?: to)?|go to|open url)")
    if not raw or not re.fullmatch(r"(?:https?://)?(?:[a-z0-9-]+\.)+[a-z0-9-]+(?::\d+)?(?:[/?#][^\s\\<>\"']*)?", raw, re.I):
        return None
    candidate = raw if "://" in raw else "https://" + raw
    try:
        parsed = urlsplit(candidate)
        if parsed.port is not None and not 1 <= parsed.port <= 65535:
            return None
    except ValueError:
        return None
    return candidate


def key_list(goal: str) -> tuple[str, ...]:
    raw = tail(goal, r"\b(?:press|hit|hotkey|shortcut)")
    if not raw:
        return ()
    # One keystroke the sentence names, not the rest of the sentence: "press ctrl+t and type x"
    # is a press of ctrl+t. Articles and a trailing "key" are the sentence's, not the key's.
    raw = re.split(r"\s+(?:and|then)\s+|,", raw.casefold())[0]
    raw = re.sub(r"^(?:the|a|an)\s+", "", raw.strip())
    raw = re.sub(r"\s+key$", "", raw)
    aliases = {"return": "enter", "escape": "esc", "control": "ctrl", "windows": "win", "spacebar": "space"}
    keys = tuple(aliases.get(part, part) for part in re.split(r"\s*\+\s*", raw.casefold()))
    valid = r"[a-z0-9]|f(?:[1-9]|1[0-9]|2[0-4])|enter|esc|tab|up|down|left|right|home|end|pageup|pagedown|delete|backspace|insert|ctrl|win|shift|alt|space"
    return keys if len(keys) <= 4 and all(re.fullmatch(valid, key) for key in keys) else ()


def coords(goal: str, marker: str) -> tuple[int, int, int, int] | None:
    # Only explicit coordinates, in order and with a known syntax.
    match = re.search(marker + r"\s*\(?(-?\d{1,5})\s*,\s*(-?\d{1,5})\)?\s*(?:to|,|\s+size)\s*\(?(-?\d{1,5})\s*,\s*(-?\d{1,5})\)?\s*$", goal, re.I)
    return tuple(map(int, match.groups())) if match else None


def absolute(path: str) -> bool:
    # Do not resolve relative, UNC, device or home-relative paths.
    return bool(re.match(r"^[a-zA-Z]:[/\\]", path) and ntpath.isabs(path)
                or posixpath.isabs(path) and not path.startswith("//"))


@dataclass(frozen=True)
class BrowserTab:
    target_id: str
    tab_id: str
    url: str | None
    refs: tuple[Mapping[str, Any], ...] = ()

    @classmethod
    def observed(cls, result: Mapping[str, Any], wanted: str | None = None) -> BrowserTab | None:
        target = literal(result.get("target_id"))
        tabs = result.get("tabs")
        selected = [tab for tab in tabs if isinstance(tab, Mapping) and tab.get("active") is True] if isinstance(tabs, list) else []
        active = selected[0] if len(selected) == 1 else {}
        direct_tab, active_tab = literal(result.get("tab_id")), literal(active.get("tab_id"))
        tab = direct_tab or active_tab
        if not target or not tab or (wanted is not None and wanted != tab):
            return None
        if wanted is None and (len(selected) > 1 or direct_tab and active_tab and direct_tab != active_tab):
            return None
        refs = result.get("refs")
        page = result.get("page")
        page_url = literal(page.get("url")) if isinstance(page, Mapping) else None
        return cls(target, tab, literal(result.get("url")) or page_url or (literal(active.get("url")) if active_tab == tab else None),
                   tuple(freeze(row) for row in refs if isinstance(row, Mapping)) if isinstance(refs, list) else ())

    def ref_named(self, label: str) -> Mapping[str, Any] | None:
        matches = [row for row in self.refs if literal(row.get("ref")) and row.get("name") == label]
        return matches[0] if len(matches) == 1 else None

    def value_verified(self, after: BrowserTab, ref: str, value: str) -> bool:
        before_rows = [row for row in self.refs if row.get("ref") == ref]
        if (self.target_id, self.tab_id) != (after.target_id, after.tab_id) or len(before_rows) != 1:
            return False
        before = before_rows[0]
        label = literal(before.get("name"))
        new = after.ref_named(label) if label and self.ref_named(label) is not None else None
        return bool(new and new.get("role") == before.get("role") and new.get("value") == value)


@dataclass(frozen=True)
class Grounded:
    id: str
    tool: str
    description: str
    arguments: Mapping[str, Any]
    risk: frozenset[str]
    control: NativeControl | None = None


@dataclass(frozen=True)
class ArgumentParser:
    observation: NativeObservation
    platform: Platform
    goal: str
    browser: BrowserTab | None = None
    session: str | None = None
    has_reveal: bool = False

    def named_control(self, *, editable: bool = False) -> NativeControl | None:
        obs = self.observation
        if obs.degraded_reason or not obs.snapshot_id:
            return None
        controls = (tuple(entry.control for entry in text_entries(obs, self.platform, {"type_text": {}}))
                    if editable else eligible_controls(obs, self.platform).controls)
        match = [control for control in controls if has(self.goal, control.label)
                 and control.element_token == f"{obs.snapshot_id}:{control.element_index}"]
        return match[0] if len(match) == 1 else None

    def browser_ref(self) -> Mapping[str, Any] | None:
        if self.browser is None:
            return None
        matches = [row for row in self.browser.refs if literal(row.get("ref"))
                   and literal(row.get("name")) and has(self.goal, row["name"])]
        return matches[0] if len(matches) == 1 else None

    def bind(self, tool: str, advertised: Mapping[str, Any]) -> Grounded | None:
        obs, goal = self.observation, self.goal
        scoped = {"pid": obs.pid, "window_id": obs.window_id}
        args: dict[str, Any] = {}
        logical: dict[str, Any] = {**scoped, "capture_id": obs.capture_id, "session": self.session}
        control = None
        rule = RULES[tool]
        description = rule.summary
        if tool in {"get_window_state", "get_browser_state", "page", "zoom", "verify_state", "browser_prepare",
                    "bring_to_front", "set_window_frame", "invoke_menu", "click", "double_click", "right_click",
                    "type_text", "set_value", "press_key", "hotkey", "scroll", "drag"}:
            args.update(scoped)
        if tool in {"click", "double_click", "right_click", "type_text", "set_value", "press_key", "hotkey", "scroll", "drag", "invoke_menu"}:
            if obs.degraded_reason:
                return None
            args["delivery_mode"] = "background"
            if obs.ui_tree_revision is not None and tool not in {"invoke_menu"}:
                args["ui_tree_revision"] = obs.ui_tree_revision
        if tool in {"click", "double_click", "right_click", "type_text", "set_value"}:
            control = self.named_control(editable=tool in {"type_text", "set_value"})
            if control is None:
                return None
            args["element_token"] = control.element_token
            description += f' “{control.label}”'
            if tool in {"click", "double_click", "right_click"} and control.role_class == "text_input":
                description += " (focus/context only)"
        if tool == "type_text":
            args.update(text=tail(goal, r"\b(?:type|enter text)"), literal=True)
        elif tool == "set_value":
            args["value"] = tail(goal, r"\b(?:to|with)")
        elif tool in {"press_key", "hotkey"}:
            keys = key_list(goal)
            if tool == "press_key" and len(keys) == 1:
                args["key"] = keys[0]
            if tool == "hotkey" and len(keys) > 1:
                args["keys"] = keys
        elif tool == "scroll":
            match = re.search(r"\bscroll\s+(up|down|left|right)(?:\s+(\d{1,2})\s*(lines?|pages?)?)?", goal, re.I)
            if match:
                args["direction"] = match[1].casefold()
                if match[2] is not None:
                    if not int(match[2]):
                        return None
                    args.update(amount=int(match[2]), by="page" if (match[3] or "").lower().startswith("page") else "line")
        elif tool in {"drag", "set_window_frame", "zoom"}:
            marker = {"drag": r"\bdrag from", "zoom": r"\bzoom(?: into)?(?: region)?", "set_window_frame": r"\b(?:window frame|move the window to|resize the window to)"}[tool]
            rectangle = coords(goal, marker)
            if rectangle is None:
                return None
            x, y, xx, yy = rectangle
            if tool == "drag":
                if not obs.capture_id or min(rectangle) < 0:
                    return None
                args.update(from_x=x, from_y=y, to_x=xx, to_y=yy, scope="window")
                logical.update({"from": (x, y), "to": (xx, yy)})
            elif tool == "zoom":
                if not obs.capture_id or min(rectangle) < 0 or not 0 < xx - x <= 500 or yy <= y:
                    return None
                args.update(x1=x, y1=y, x2=xx, y2=yy)
                logical["region"] = rectangle
            else:
                if xx <= 0 or yy <= 0:
                    return None
                args.update(x=x, y=y, width=xx, height=yy)
                logical["frame"] = rectangle
        elif tool == "invoke_menu":
            raw = tail(goal, r"\bmenu")
            if raw:
                path = tuple(part.strip() for part in raw.split(">"))
                if all(path) and len(path) <= 8:
                    args["path"] = path
        elif tool == "launch_app":
            name = tail(goal, r"\b(?:launch|start app|open app)")
            if name and re.fullmatch(r"[\w .+()&-]{1,100}", name):
                args["name"] = name
                description += f' “{name}”'
        elif tool == "kill_app":
            if not any(has(goal, alias) for alias in rule.aliases):
                return None  # never broaden 'close tab/window' to a whole process
            args["pid"] = obs.pid
        elif tool == "bring_to_front" and self.has_reveal:
            return None  # the specialised recovery row is the sole reveal offer
        elif tool == "get_guide":
            topic = tail(goal, r"\bguide(?: for)?")
            if topic and topic.lower() in {"overview", "drag", "browser", "permissions", "batching", "menus"}:
                args["topic"] = topic.lower()
        elif tool == "parse_visual_regions":
            args["capture_id"] = obs.capture_id
        elif tool == "verify_state":
            label = tail(goal, r"\bverify(?: that)?(?: element)?")
            if label and label.casefold() in {"window exists", "this window exists"}:
                args["expect"] = ({"window": {"exists": True}},)
            elif label and label.casefold().endswith(" exists"):
                selector = label[:-8].strip().strip('\"\'')
                if selector:
                    args["expect"] = ({"element": {"selector": {"label_contains": selector}, "exists": True}},)
        elif tool == "clipboard_read" and any(has(goal, x) for x in ("read clipboard", "what is on the clipboard", "show clipboard text")):
            args["include_text"] = True
        elif tool == "clipboard_write":
            if any(has(goal, x) for x in ("copy this", "copy selection", "copy selected text")) and not obs.degraded_reason:
                args["text"] = literal(obs.selected_text)
            else:
                args["text"] = tail(goal, r"\b(?:copy text|write to clipboard|clipboard write)")
        elif tool == "page":
            if has(goal, "query dom"):
                args.update(action="query_dom", css_selector=tail(goal, r"\bquery dom(?: for)?"))
                if not args["css_selector"]:
                    return None
            elif any(has(goal, alias) for alias in rule.aliases):
                args["action"] = "get_text"
        elif tool == "get_browser_state":
            query = tail(goal, r"\bbrowser state query")
            if query:
                args["query"] = query
        elif tool == "browser_prepare":
            args.update(allow_launch=False, strategy={"kind": "existing_profile"})
        elif tool.startswith("browser_"):
            if self.browser is None:
                return None
            args.update(tab_id=self.browser.tab_id, target_id=self.browser.target_id)
            ref = self.browser_ref()
            if tool == "browser_navigate":
                args["url"] = url(goal)
                if args["url"]:
                    description += f' to {args["url"]}'
            elif tool in {"browser_click", "browser_type", "browser_select", "browser_pointer", "browser_download", "browser_set_input_files"}:
                if ref is None:
                    return None
                args["ref"] = ref["ref"]
                description += f' “{ref["name"]}”'
                if tool == "browser_type":
                    args["text"] = tail(goal, r"\b(?:with text|with|text)")
                elif tool == "browser_select":
                    args["value"] = tail(goal, r"\b(?:value|to)")
                elif tool == "browser_pointer":
                    action = next((name for name in ("hover", "right click", "double click", "scroll") if has(goal, name)), None)
                    if not action:
                        return None
                    args["action"] = action.replace(" ", "_")
                    if action == "scroll":
                        delta = tail(goal, r"\bdelta")
                        if not delta or not re.fullmatch(r"-?\d{1,4}", delta):
                            return None
                        args["delta_y"] = int(delta)
                elif tool in {"browser_download", "browser_set_input_files"}:
                    path = tail(goal, r"\b(?:to directory|destination)" if tool == "browser_download" else r"\b(?:from file|files?)")
                    if not path or not absolute(path):
                        return None
                    if tool == "browser_download":
                        args["destination_root"] = logical["directory"] = path
                    else:
                        args["files"] = (path,)
            elif tool == "browser_dialog":
                args["action"] = next((verb for verb in ("accept", "dismiss", "inspect") if has(goal, verb + " dialog")), None)
            elif tool == "browser_motion_policy":
                args["mode"] = next((mode for mode in ("reduce", "default") if has(goal, mode + " motion")), None)
        if self.session:
            args["session"] = self.session
        capability = catalogue.BY_TOOL[tool]
        # Catalogue logical names may differ from driver wire keys. Enforce both,
        # never use guessed values to satisfy an advertised required property.
        logical.update(args)
        schema = advertised.get("inputSchema", {})
        required = schema.get("required", ())
        if any(logical.get(need) is None for need in capability.needs) or any(args.get(key) is None for key in required):
            return None
        properties = schema.get("properties")
        if isinstance(properties, Mapping):
            args = {key: value for key, value in args.items() if key in properties}
        if any(value is None for value in args.values()):
            return None
        readonly = (capability.kind == catalogue.READ or tool in {"get_browser_state", "page"}
                    or tool == "clipboard_read" and not args.get("include_text"))
        return Grounded(f"cua:{tool}", tool, description[:180].rstrip() + ".", freeze(args),
                        frozenset() if readonly else frozenset({capability.kind}), control)

    def full_band(self, tools: Mapping[str, Any]) -> tuple[Grounded, ...]:
        """The full action list: every offerable driver tool bound to this observation.

        No word filter and no CAP - this is what the decision model picks from when the
        shortlist found nothing, or when the shortlist's pick was not good enough. A tool
        whose arguments cannot be grounded here (bind returns None) is left out rather than
        offered with invented values.
        """
        rows = []
        for candidate_id in catalogue.candidate_ids(tools):
            _, tool = candidate_id.split(":", 1)
            if tool not in RULES:
                continue
            row = self.bind(tool, tools[tool])
            if row is not None:
                rows.append(row)
        return tuple(rows)

    def band(self, tools: Mapping[str, Any]) -> tuple[Grounded, ...]:
        matched = []
        ready = {}
        goal_words = set(words(re.sub(r"https?://\S+", "", self.goal)))
        for candidate_id in catalogue.candidate_ids(tools):
            _, tool = candidate_id.split(":", 1)
            if tool not in RULES:
                continue
            rule = RULES[tool]
            aliases = [4 + len(words(alias)) for alias in rule.aliases if has(self.goal, alias)]
            tokens = set(tool.split("_")) - {"get", "set", "window", "browser", "to", "the", "state"}
            score = max(aliases, default=0) + len(goal_words & tokens)
            if tool == "get_browser_state" and self.browser is None and url(self.goal):
                score += 8
            if not score and tool not in FALLBACK:
                continue
            # Avoid offering the plain click as the semantic interpretation of a
            # right/double click, and do not reroute a browser-specific key action.
            if tool == "click" and any(has(self.goal, phrase) for phrase in ("right click", "double click", "browser click", "click on the page")):
                continue
            row = self.bind(tool, tools[tool])
            if row is None:
                continue
            ready[tool] = row
            if score:
                matched.append((score, tool))
        matched.sort(key=lambda item: (-item[0], item[1]))
        order = [tool for _, tool in matched] or list(FALLBACK)
        return tuple(ready[tool] for tool in order if tool in ready)[:CAP]
