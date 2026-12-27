"""Use the vendor CLIs with the user's existing subscriptions, without an API key.

The agent bridge converts vendor replies to tool calls. The text bridge carries
plain replies and optional screenshots without exposing the agent's tools.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import uuid
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from jevdive.codex_server import Rpc

REPLY_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["say", "calls", "done"],
    "properties": {
        "say": {"type": "string"},
        "done": {"type": "boolean"},
        "calls": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["name", "arguments_json"],
                "properties": {"name": {"type": "string"}, "arguments_json": {"type": "string"}},
            },
        },
    },
}

REPLY_RULES = """# How you act
You are the brain of JevDive, a program that controls this Windows PC for the user. You have no tools of
your own in this session, and you need none: JevDive carries out every action you list in "calls" on the
real screen, then shows you a new screenshot. Listing a call IS clicking, typing or pointing. Never say you
cannot interact with the screen.

Reply with ONLY one JSON object, no prose and no code fence:
{"say": "<text for the user>", "calls": [{"name": "<action name>", "arguments_json": "<the action's arguments as a JSON object, encoded as a string>"}], "done": <true or false>}
- To act, list one or more calls from the actions above. They run in order.
- Be fast: when these calls will finish the task (open an app, press a shortcut, type the text asked for), set
  "done" to true and put what you did in "say". JevDive runs them and stops without showing you the screen
  again. Set "done" to false when you need to see the result before the next step.
- When the task is finished, or you need the user, put your answer in "say" and leave "calls" empty.
- Do not run shell commands or read files. Only the listed actions touch the computer."""

Runner = Callable[[list[str], str, Path], str]
ANSI = re.compile(r"\x1b\[[0-9;]*m")  # colours, which some CLIs print even with NO_COLOR


@dataclass(frozen=True)
class CliBackend:
    """One vendor CLI: how to find it, how to call it, and how the user signs in."""

    name: str
    label: str
    exe: str
    default_model: str | None
    sign_in: str  # what the user runs once, in a terminal
    argv: Callable[["CliBackend", Path, Path | None, str | None], list[str]] | None = None
    client: Callable[["CliBackend"], Any] | None = None  # or a faster client that keeps the CLI running

    def path(self) -> str | None:
        return shutil.which(self.exe)


def _opencode_argv(b: CliBackend, work: Path, image: Path | None, model: str | None) -> list[str]:
    argv = [b.path() or b.exe, "run", "-f", str(work / "prompt.txt")]
    if model:
        argv += ["-m", model]
    if image:
        argv += ["-f", str(image)]
    return argv + ["--", "Follow the instructions in the attached prompt.txt. The attached image is the screen."]


def _gemini_argv(b: CliBackend, work: Path, image: Path | None, model: str | None) -> list[str]:
    text = "Follow the instructions in @prompt.txt" + (" The screen is @screen.jpg" if image else "")
    argv = [b.path() or b.exe, "-p", text]
    return argv + (["-m", model] if model else [])


def _warm_codex(b: CliBackend):
    from jevdive.codex_server import CodexClient

    return CodexClient(b)


BACKENDS: dict[str, CliBackend] = {
    b.name: b
    for b in (
        CliBackend("chatgpt", "ChatGPT plan (Codex CLI)", "codex", None, "codex login", client=_warm_codex),
        CliBackend("opencode", "OpenCode (its Go plan or your providers)", "opencode", None,
                   "opencode auth login", _opencode_argv),
        CliBackend("gemini-cli", "Google account (Gemini CLI)", "gemini", None, "gemini  (sign in with Google once)",
                   _gemini_argv),
    )
}


def render_lines(messages: list[dict]) -> list[str]:
    """The conversation as plain-text lines; images are attached separately."""
    lines: list[str] = []
    for m in messages:
        role, content = m.get("role"), m.get("content")
        if isinstance(content, list):
            text = " ".join(p.get("text", "") for p in content if p.get("type") == "text")
            if any(p.get("type") == "image_url" for p in content):
                text += " [screenshot]"
        else:
            text = content or ""
        if role == "system":
            lines += ["# Instructions", text, ""]
        elif role == "user":
            lines += [f"USER: {text}"]
        elif role == "assistant":
            if text:
                lines += [f"YOU SAID: {text}"]
            for c in m.get("tool_calls") or []:
                fn = c["function"]
                lines += [f"YOU CALLED: {fn['name']}({fn['arguments']})"]
        elif role == "tool":
            lines += [f"RESULT: {text}"]
    return lines


def render_tools(tools: list[dict]) -> str:
    lines = ["# Actions JevDive can do for you"]
    for t in tools:
        fn = t["function"]
        params = json.dumps(fn.get("parameters", {}).get("properties", {}), separators=(",", ":"))
        lines += [f"- {fn['name']}: {fn['description']} Arguments: {params}"]
    lines += ["", "The newest screenshot is attached. Coordinates are positions in that image."]
    return "\n".join(lines)


def render_prompt(messages: list[dict], tools: list[dict]) -> str:
    """The whole conversation as one plain-text prompt; images are attached separately."""
    # Coding-agent CLIs answer "control the PC" with "I can't" or a made-up "Clicked it."
    # Framed as planning that returns data, they list real actions (tested on Codex).
    lines = [
        "This is a planning task: look at the screenshot and decide the next UI actions, returned as data.",
        "You do not execute anything yourself; JevDive runs the actions you return.",
        "",
        *render_lines(messages),
        "",
        render_tools(tools),
        "",
        REPLY_RULES,
    ]
    return "\n".join(lines)


def newest_image(messages: list[dict]) -> bytes | None:
    for m in reversed(messages):
        content = m.get("content")
        if isinstance(content, list):
            for p in content:
                if p.get("type") == "image_url":
                    url = p["image_url"]["url"]
                    return base64.b64decode(url.split(",", 1)[1])
    return None


def parse_reply(text: str) -> SimpleNamespace:
    """The CLI's JSON reply as an OpenAI-style message with tool calls."""
    data = _first_json_object(text)
    if data is None:
        return SimpleNamespace(content=text.strip(), tool_calls=[])
    calls = [tool_call(c) for c in data.get("calls") or [] if isinstance(c, dict)]
    return SimpleNamespace(content=str(data.get("say") or ""), tool_calls=calls, done=data.get("done") is True)


def tool_call(c: dict) -> SimpleNamespace:
    """One entry of the reply's "calls" as an OpenAI-style tool call."""
    args = c.get("arguments_json", c.get("arguments", {}))
    if not isinstance(args, str):
        args = json.dumps(args)
    return SimpleNamespace(id=f"call_{uuid.uuid4().hex[:12]}", type="function",
                           function=SimpleNamespace(name=c.get("name", ""), arguments=args))


_KEY = re.compile(r'"((?:[^"\\]|\\.)*)"\s*:\s*')
_GAP = re.compile(r"[\s,]*")


class ReplyStream:
    """Reads the JSON reply while the model is still writing it. `feed` returns the entries of "calls" whose
    objects have closed, so the first action can run while the rest is written; `say` fills in once complete."""

    def __init__(self) -> None:
        self.text = ""
        self.say: str | None = None
        self.calls: list[dict] = []
        self._pos: int | None = None  # how far the reply has been read, once its opening brace is seen
        self._in_calls = False

    def feed(self, delta: str) -> list[dict]:
        self.text += delta
        found: list[dict] = []
        decode = json.JSONDecoder().raw_decode
        while True:
            if self._pos is None:
                start = self.text.find("{")
                if start == -1:
                    return found
                self._pos = start + 1
            at = _GAP.match(self.text, self._pos).end()
            if at >= len(self.text) or (not self._in_calls and self.text[at] == "}"):
                return found
            if self._in_calls and self.text[at] == "]":
                self._in_calls, self._pos = False, at + 1
                continue
            if self._in_calls:
                value_at = at
            else:
                key = _KEY.match(self.text, at)
                if key is None or key.end() >= len(self.text):
                    return found  # the key, or its value, is still being written
                if key.group(1) == "calls" and self.text[key.end()] == "[":
                    self._in_calls, self._pos = True, key.end() + 1
                    continue
                value_at = key.end()
            try:
                value, end = decode(self.text, value_at)
            except json.JSONDecodeError:
                return found
            if self._in_calls and isinstance(value, dict):
                self.calls.append(value)
                found.append(value)
            elif not self._in_calls and key.group(1) == "say" and isinstance(value, str):
                self.say = value
            self._pos = end


def _first_json_object(text: str) -> dict | None:
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
    start = text.find("{")
    while start != -1:
        try:
            obj, _ = json.JSONDecoder().raw_decode(text[start:])
            if isinstance(obj, dict) and ("calls" in obj or "say" in obj):
                return obj
        except json.JSONDecodeError:
            pass
        start = text.find("{", start + 1)
    return None


def run_cli(argv: list[str], stdin: str, cwd: Path, timeout: float = 120) -> str:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(argv, input=stdin, cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout, creationflags=flags,
                              env={**os.environ, "NO_COLOR": "1"})
    except FileNotFoundError:
        raise RuntimeError(f"{argv[0]} is not installed") from None
    except subprocess.TimeoutExpired:
        # Some CLIs retry forever on a refused request (OpenCode's free tier does).
        raise RuntimeError(f"{Path(argv[0]).stem} gave no answer in {timeout:.0f} s") from None
    if proc.returncode != 0:
        raise RuntimeError(f"{argv[0]} failed ({proc.returncode}): {_last_lines(proc.stderr or proc.stdout)}")
    if not proc.stdout.strip():
        # OpenCode exits with 0 when its sign-in has expired; an empty reply would pass for a finished task.
        raise RuntimeError(f"{Path(argv[0]).stem} gave no answer: {_last_lines(proc.stderr) or 'it printed nothing'}")
    return proc.stdout


def _last_lines(text: str, count: int = 3) -> str:
    lines = [line.strip() for line in ANSI.sub("", text).splitlines()]
    return " | ".join([line for line in lines if line][-count:])


@dataclass
class CliClient:
    """Duck-types `openai.OpenAI` for the one call the agent makes."""

    backend: CliBackend
    run: Runner = run_cli
    chat: SimpleNamespace = field(init=False)

    def __post_init__(self) -> None:
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, model: str | None, messages: list[dict], tools: list[dict] | None = None, **_) -> SimpleNamespace:
        work = Path(tempfile.mkdtemp(prefix="jevdive-"))
        try:
            prompt = render_prompt(messages, tools or [])
            (work / "prompt.txt").write_text(prompt, encoding="utf-8")
            image = None
            screen = newest_image(messages)
            if screen:
                image = work / "screen.jpg"
                image.write_bytes(screen)
            argv = self.backend.argv(self.backend, work, image, model or self.backend.default_model)
            reply = self.run(argv, prompt, work)
        finally:
            # A CLI that timed out or left a child process behind can still hold
            # this directory on Windows (WinError 32). Failing to remove a temp
            # directory must not replace the reply, or the real error, with a
            # cleanup error; the OS reclaims the temp folder later.
            try:
                shutil.rmtree(work, ignore_errors=True)
            except OSError:
                pass
        return SimpleNamespace(choices=[SimpleNamespace(message=parse_reply(reply))])


_text_rpc: Rpc | None = None
_text_rpc_lock = threading.Lock()


def _codex_text(model: str | None, messages: list[dict]) -> str:
    from jevdive.codex_server import AppServer

    system = "\n\n".join(m["content"] for m in messages if m.get("role") == "system" and m.get("content"))
    conversation = [m for m in messages if m.get("role") != "system"]
    parts = [{"type": "text", "text": "\n".join(render_lines(conversation))}]
    for message in conversation:
        content = message.get("content")
        if isinstance(content, list):
            for part in content:
                if part.get("type") == "image_url":
                    parts.append({"type": "image", "url": part["image_url"]["url"]})

    global _text_rpc
    # Keep the server warm, not the conversation. Serialize full turns: they share one RPC inbox.
    with _text_rpc_lock:
        try:
            if _text_rpc is None:
                _text_rpc = AppServer()
            started = _text_rpc.call("thread/start", {
                "ephemeral": True, "sandbox": "read-only", "approvalPolicy": "never", "model": model or None,
                "cwd": tempfile.gettempdir(), "baseInstructions": system,
            })
            text = "".join(_text_rpc.stream({"threadId": started["thread"]["id"], "input": parts}))
            if not text:
                raise RuntimeError("ChatGPT gave no text")
            return text
        except RuntimeError as error:
            rpc, _text_rpc = _text_rpc, None
            if rpc is not None:
                with suppress(OSError, RuntimeError):
                    rpc.close()
            if not str(error):
                raise RuntimeError("ChatGPT could not compose text") from error
            raise


@dataclass
class TextClient:
    """Expose the composer's OpenAI-shaped call without the agent's tool protocol."""

    backend: CliBackend
    chat: SimpleNamespace = field(init=False)

    def __post_init__(self) -> None:
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(
        self, *, model: str | None = None, messages: list[dict], max_tokens: int | None = None,
        temperature: float | None = None, **_: Any,
    ) -> SimpleNamespace:
        # The vendor CLIs do not expose the API's token and temperature controls here.
        text = _codex_text(model, messages) if self.backend.name == "chatgpt" else self._run(model, messages)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))], model=model)

    def _run(self, model: str | None, messages: list[dict]) -> str:
        argv = self.backend.argv
        if argv is None:
            raise RuntimeError(f"{self.backend.label} has no CLI command")
        work = Path(tempfile.mkdtemp(prefix="jevdive-"))
        try:
            prompt = "\n".join(render_lines(messages))
            (work / "prompt.txt").write_text(prompt, encoding="utf-8")
            image = None
            screen = newest_image(messages)
            if screen is not None:
                image = work / "screen.jpg"
                image.write_bytes(screen)
            return run_cli(argv(self.backend, work, image, model or self.backend.default_model), prompt, work).strip()
        finally:
            # Do not let a Windows file lock mask the reply or the provider error.
            with suppress(OSError):
                shutil.rmtree(work, ignore_errors=True)
