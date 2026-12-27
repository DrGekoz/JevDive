"""JevDive's engine: the agent, screen, input and settings, driven over stdin/stdout.

The desktop shell (Electron) starts `jevdive engine` and talks to it in JSON lines.

Shell -> engine, one object per line: {"type": "<command>", "id"?: n, ...fields}
A command with an "id" gets {"type": "reply", "id": n, "ok": true, "result": ...}
or {"type": "reply", "id": n, "ok": false, "error": "..."}.

Engine -> shell events: ready, summon, toggle, status, tool, say, error, overlay,
working, confirm, finished, recording, transcript. Overlay coordinates are physical
screen pixels of the primary display.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import threading
import time
from concurrent.futures import Future
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse
from typing import Any, Callable

from jevdive import __version__, secrets
from jevdive import commands
from jevdive.bridges import BACKENDS
from jevdive.config import FREE_TIER_HINT, PRESETS, Config, load_config, save_config
from jevdive.logs import private
from jevdive.setup import Setup, data_dir
from jevdive.speech import closing_caption, make_speaker, voices_for

log = logging.getLogger("jevdive.engine")

Emit = Callable[[dict], None]
CONFIRM_TIMEOUT = 120
LOCAL_PROVIDERS = ("ollama", "lmstudio", "magnitude")

KEY_HELP = {
    "openai": "platform.openai.com/api-keys",
    "anthropic": "console.anthropic.com/settings/keys",
    "gemini": "aistudio.google.com/apikey  (free tier)",
    "openrouter": "openrouter.ai/keys",
    "xai": "console.x.ai",
    "groq": "console.groq.com/keys",
    "mistral": "console.mistral.ai/api-keys",
    "together": "api.together.ai/settings/api-keys",
    "fireworks": "fireworks.ai/api-keys",
    "deepinfra": "deepinfra.com/dashboard?tab=api-keys",
    "github": "github.com/settings/personal-access-tokens",
    "nvidia": "build.nvidia.com  (free credits)",
    "ollama": "No key: run `ollama serve`",
    "lmstudio": "No key: start the local server in LM Studio",
}
LABELS = {
    "openai": "OpenAI", "anthropic": "Anthropic (Claude)", "gemini": "Google Gemini", "xai": "xAI Grok",
    "groq": "Groq", "mistral": "Mistral", "together": "Together AI", "openrouter": "OpenRouter",
    "fireworks": "Fireworks AI", "deepinfra": "DeepInfra", "github": "GitHub Models",
    "nvidia": "NVIDIA (NIM)",
    "ollama": "Ollama (on this PC)", "lmstudio": "LM Studio (on this PC)", "magnitude": "JevDive Inference",
}
def _base_url(value) -> str | None:
    """A provider endpoint: http(s) only, since the key is sent there."""
    url = str(value or "").strip()
    if not url:
        return None
    if urlparse(url).scheme not in ("http", "https") or not urlparse(url).netloc:
        raise ValueError("Base URL must start with http:// or https://")
    return url


MODIFIERS = {"<ctrl>", "<alt>", "<shift>", "<cmd>"}


def _hotkey(value) -> str:
    """A global shortcut in pynput form, such as <ctrl>+<alt>+o, with a modifier and a key."""
    from pynput import keyboard

    hotkey = str(value or "").strip().lower()
    parts = hotkey.split("+")
    if not (MODIFIERS & set(parts)) or not (set(parts) - MODIFIERS):
        raise ValueError("The shortcut needs a modifier (Ctrl, Alt, Shift or Win) and one other key")
    try:
        keyboard.HotKey.parse(hotkey)
    except ValueError:
        raise ValueError(f"Not a key combination: {value}") from None
    return hotkey


STOP_KEY_NAMES = {
    "esc", "tab", "space", "enter", "backspace", "delete", "insert", "home", "end", "page_up", "page_down",
    "up", "down", "left", "right", "pause", "print_screen", "scroll_lock", "caps_lock", "num_lock", "menu",
}
THEMES = ("paper", "night", "system")


def _stop_key(value) -> str:
    """The key that stops a task when pressed twice: Esc, an F-key, a letter or a digit."""
    key = str(value or "").strip().lower()
    if key in STOP_KEY_NAMES:
        return key
    if re.fullmatch(r"f(?:[1-9]|1\d|2[0-4])", key):
        return key
    if len(key) == 1 and key.isprintable():
        return key
    raise ValueError("The stop key is one key, pressed twice: Esc, an F-key, a letter or a digit")


def _theme(value) -> str:
    theme = str(value or "").strip().lower()
    if theme not in THEMES:
        raise ValueError(f"theme must be one of {', '.join(THEMES)}")
    return theme


def _speed(value, default: float) -> float:
    try:
        return min(max(float(value), 0.0), 2.0)
    except (TypeError, ValueError):
        return default


MAX_INSTRUCTIONS = 4000
PROVIDER_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")  # also a keychain account name and a Settings label
MIC_STALL_SECONDS = 3.0  # an open microphone sends sound 20 times a second; this long without any, it is gone
AWAKE_SECONDS = 10  # after "Jev" alone, or the shortcut, the next sentence needs no wake word
WAKE = re.compile(r"^\s*(?:(?:hey|hi|ok|okay)[\s,]+)?(?:jev\s*dive|jev)\b[\s,.!?:;-]*(.*)$", re.I | re.S)
# Being addressed with no task: "Hey Jev" on its own, or a greeting straight after it. Anything else
# after the wake word is a task and keeps going to the decision loop.
CHATTER = re.compile(
    r"^(?:hey|hi|hello|yo|good\s+(?:morning|afternoon|evening|night)|"
    r"how\s+are\s+you(?:\s+doing)?(?:\s+today)?|how(?:'s|s|\s+is)\s+it\s+going|how\s+are\s+things|"
    r"what(?:'s|s|\s+is)\s+up|you\s+there|are\s+you\s+there|can\s+you\s+hear\s+me|do\s+you\s+hear\s+me|"
    r"who\s+are\s+you|what\s+can\s+you\s+do|thanks|thank\s+you|cheers|nice(?:\s+(?:work|one))?|"
    r"good\s+(?:job|work)|well\s+done|ok|okay|jev|jev\s*dive)"
    r"(?:[,!.]|\s+(?:there|then|again|mate|buddy|dude|man|folks|everyone|sir|thanks|cheers|jev|jev\s*dive))*"
    r"\s*[.!?]*\s*$",
    re.I,
)
REPLY_TOKENS = 160  # a spoken line or two, never an essay
REPLY_SPEECH_LINES = 4  # recent utterances handed to the LLM as context
REPLY_FALLBACK = "I'm here, but I couldn't reach the model just now."
CHAT_SYSTEM = (
    "You are JevDive, the user's assistant on their computer. Answer the question or do the writing the "
    "user asked for, directly and concisely. This is a conversation: you cannot see or touch the screen "
    "here, so never claim you clicked, opened or looked at anything. Reply with the answer only: no "
    "preamble, no markdown fences."
)
CHAT_TURNS = 8  # conversation turns carried as context for the next question


def _reply_instruction(text: str) -> str:
    """The composer instruction for a conversational turn: an answer, never a task."""
    said = text.strip()
    if said:
        return (
            f'The user said out loud, to you: "{said}". This is a conversational turn: they asked for '
            "nothing on the computer, so no task, no tool and no action - just answer them. Reply in one "
            "or two short sentences, as speech, concrete and warm. No markdown, no lists."
        )
    return (
        'The user said only your wake word ("Hey Jev") out loud: they have your attention and have not '
        "said what they want yet. This is a conversational turn: no task. Reply in one short sentence, as "
        "speech, and invite them to say what they need. No markdown, no lists."
    )


YES = re.compile(r"^\s*(?:yes|yeah|yep|yup|allow|do it|go ahead|sure|okay|ok|confirm|approve)\b", re.I)
NO = re.compile(r"^\s*(?:no|nope|deny|don't|do not|stop|cancel|wait)\b", re.I)
# Closing JevDive itself names it, so "quit" or "close the tab" never closes the app.
QUIT = re.compile(r"^\s*(?:(?:hey|hi|ok|okay)[\s,]+)?(?:"
                  r"(?:jev\s*dive|jev)[\s,]+(?:please\s+)?(?:quit|exit|shut\s+down|close\s+yourself|turn\s+off)"
                  r"|(?:please\s+)?(?:quit|exit|close|shut\s+down|turn\s+off)\s+(?:jev\s*dive|jev)"
                  r")[\s.!]*$", re.I)


def _voice(value, current: str) -> str:
    if value not in (*voices_for(), current):  # current: one set by hand in the config file
        raise ValueError(f"unknown voice {value!r}")
    return value


def _instructions(value) -> str:
    text = str(value or "").strip()
    if len(text) > MAX_INSTRUCTIONS:
        raise ValueError(f"custom instructions are limited to {MAX_INSTRUCTIONS} characters")
    return text


SETTABLE = ("provider", "model", "base_url", "mouse_speed", "confirm_all_actions", "grab_selection", "wake_word",
            "instructions", "microphone", "speak_captions", "speaker_voice", "stop_key", "theme",
            "voice_allow_words", "voice_deny_words", "gate_threshold", "llm_vision", "decision_images",
            "modelless_actions")

# The Voice Allow gate: what a spoken answer may be to approve or refuse a pending prompt.
ALLOW_WORDS = ("allow", "granted", "continue", "go ahead", "yes", "do it", "confirm", "ok", "okay", "yeah", "yep", "sure")
DENY_WORDS = ("no", "deny", "stop", "cancel", "nope", "don't", "dont")
MAX_GATE_WORDS = 30


def _gate_list(value: str) -> list[str]:
    return [word.strip() for word in str(value or "").split(",") if word.strip()]


def _gate_threshold(value) -> float:
    """The context gate confidence threshold, clamped to 0..1."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError("the context gate threshold must be a number between 0 and 1")
    if not 0.0 <= number <= 1.0:
        raise ValueError("the context gate threshold must be between 0 and 1")
    return round(number, 2)


def _gate_words(value) -> str:
    """Comma-separated gate words, lowercased and deduplicated."""
    words: list[str] = []
    for part in str(value or "").replace("\n", ",").split(","):
        word = " ".join(part.lower().split())
        if word and word not in words:
            words.append(word[:40])
    return ", ".join(words[:MAX_GATE_WORDS])


def voice_verdict(text: str, allow: tuple[str, ...] | list[str], deny: tuple[str, ...] | list[str]) -> bool | None:
    """True to approve, False to refuse, None when the utterance is not an answer."""
    cleaned = " ".join(re.sub(r"[^\w\s']", " ", str(text or "").lower()).split())
    if not cleaned:
        return None
    for phrase in deny:
        if cleaned == phrase or cleaned.startswith(phrase + " "):
            return False
    for phrase in allow:
        if cleaned == phrase or cleaned.startswith(phrase + " "):
            return True
    return None


def providers(cfg: Config | None = None) -> list[dict]:
    """Every provider the settings screen offers, plans first.

    A provider the user configured themselves (any name, its own endpoint and
    model) is listed too, so Settings can select it. Settings also offers an
    empty "custom" row to type a new one into.
    """
    out = []
    for b in BACKENDS.values():
        out.append({"id": b.name, "label": b.label, "kind": "plan", "default_model": b.default_model or "",
                    "installed": b.path() is not None, "sign_in": b.sign_in, "has_key": False, "help": "",
                    "hint": "", "custom": False})
    for pid, (base, model, _) in sorted(PRESETS.items(), key=lambda kv: LABELS.get(kv[0], kv[0])):
        kind = "local" if pid in LOCAL_PROVIDERS else "api"
        out.append({"id": pid, "label": LABELS.get(pid, pid), "kind": kind, "default_model": model or "",
                    "base_url": base, "installed": True, "sign_in": "", "help": KEY_HELP.get(pid, ""),
                    "hint": FREE_TIER_HINT.get(pid, ""), "custom": False,
                    "has_key": bool(secrets.get_key(pid))})
    if cfg is not None and cfg.provider not in BACKENDS and cfg.provider not in PRESETS:
        out.append({"id": cfg.provider, "label": cfg.provider, "kind": "api", "default_model": cfg.model or "",
                    "base_url": cfg.base_url or "", "installed": True, "sign_in": "", "help": "",
                    "hint": "", "custom": True, "has_key": bool(secrets.get_key(cfg.provider))})
    return out


def custom_provider_saved(cfg: Config) -> bool:
    """True when the chosen provider is not on the list of built-in ones."""
    return cfg.provider not in BACKENDS and cfg.provider not in PRESETS


def is_ready(cfg: Config) -> bool:
    """True when the chosen provider can answer: a signed-in CLI, a local server, or a key."""
    if cfg.provider in BACKENDS:
        return BACKENDS[cfg.provider].path() is not None
    try:
        _, _, key = cfg.resolve()
    except ValueError:
        return False
    return key != "not-needed" or cfg.provider in LOCAL_PROVIDERS or bool(cfg.base_url)


@dataclass
class Engine:
    cfg: Config
    emit: Emit
    make_agent: Callable[["Engine"], Any]  # builds an Agent wired to this engine
    save: Callable[[Config], Any] = save_config
    on_saved: Callable[[Config], Any] = lambda cfg: None  # e.g. re-register the hotkey
    quick: Callable[[str], str | None] = lambda text: None  # answers simple commands without the model
    quick_action: Callable[[Any], str | None] = lambda action: None
    overlay: Any = None  # tools.Overlay the shell draws from; None when there is nothing to draw on
    reader: Any = None  # elements.Reader: the controls on screen, for anchoring an annotation
    recorder: Any = None  # voice.Recorder, or None when there is no microphone support
    speaker: Any = None  # speech.Speaker, or None when the speak extra is not installed
    _speech_installing: bool = False  # a Kokoro download is in flight
    _speech_stop: threading.Event = field(default_factory=threading.Event)
    captions: list[str] = field(default_factory=list)  # spoken so far in this task
    transcribe: Callable[[bytes], str] | None = None
    recording: bool = False
    awake_until: float = 0.0  # until then a sentence needs no wake word
    asking: bool = False  # a review is waiting for Allow or Deny
    muted: bool = False  # the user turned the microphone off: keep it off
    mic_error: str | None = None  # why the microphone last failed to open, reported once
    early: tuple[int, Future] | None = None  # a transcript started at the speaker's last pause, and its version
    agent: Any = None
    running: bool = False
    context: dict = field(default_factory=dict)
    setup: Setup = field(default_factory=Setup)  # the managed venv and binaries under the app data dir
    _listen_lock: threading.Lock = field(default_factory=threading.Lock)  # listen/stop never overlap
    _confirm: threading.Event = field(default_factory=threading.Event)
    _confirm_ok: bool = False
    _confirm_text: str | None = None  # the edited text from an editable Allow gate
    _voice_gate_open: bool = False  # an Allow prompt is waiting for an answer
    _voice_gate_heard: bool = False  # a partial arrived while the prompt was open
    decision_running: bool = False
    decision_stop: threading.Event = field(default_factory=threading.Event)
    downloads: dict = field(default_factory=dict)  # repo/filename -> decision_tab.Download
    rolling_speech: list = field(default_factory=list)  # (monotonic, text) for the context gate's last 30 s
    gate_pending: dict | None = None  # {"text", "until"} while "Did you mean me?" waits for yes or no
    call_active: bool = False  # a call session is open: each utterance continues the same history
    call_history: list = field(default_factory=list)  # the CUA history carried across a call
    chat_history: list = field(default_factory=list)  # recent chat turns: [{"role", "text"}]
    call_goal: str = ""  # the goal the call is on
    live_transcript: dict | None = None  # the newest speech text: {"text", "partial", "seq"}
    live_seq: int = 0

    # -- protocol --------------------------------------------------------------

    def handle_line(self, line: str) -> None:
        try:
            msg = json.loads(line)
            if not isinstance(msg, dict) or not isinstance(msg.get("type"), str):
                raise ValueError("expected an object with a string 'type'")
        except (json.JSONDecodeError, ValueError) as e:
            self.emit({"type": "error", "text": f"Bad message: {e}"})
            return
        handler = COMMANDS.get(msg["type"])
        msg_id = msg.get("id")
        try:
            if handler is None:
                raise ValueError(f"unknown command {msg['type']!r}")
            result = handler(self, msg)
            if msg_id is not None:
                self.emit({"type": "reply", "id": msg_id, "ok": True, "result": result})
        except Exception as e:  # the shell shows it; the engine keeps running
            log.exception("command %s failed", msg.get("type"))
            if msg_id is not None:
                self.emit({"type": "reply", "id": msg_id, "ok": False, "error": str(e)})
            else:
                self.emit({"type": "error", "text": str(e)})

    def on_agent_event(self, kind: str, text: str) -> None:
        kinds = {"assistant": "say", "answer": None}
        kind = kinds.get(kind, kind)
        if kind:
            self.emit({"type": kind, "text": text})
        if kind == "say":
            self.speak(text)

    # -- commands ----------------------------------------------------------------

    def hello(self, _msg: dict) -> dict:
        return {"version": __version__, "ready": is_ready(self.cfg), "voice": self.recorder is not None,
                "listening": self.listening(), "setup_ready": self.setup.ready(), "theme": self.cfg.theme,
                "stop_key": self.cfg.stop_key}

    def setup_status(self, _msg: dict) -> dict:
        return self.setup.status()

    def setup_install(self, msg: dict) -> dict:
        target = str(msg.get("component") or "all")
        self.setup.install_async(target, self.emit)
        return {"started": True, "component": target}

    def get_settings(self, _msg: dict) -> dict:
        return {"config": {k: getattr(self.cfg, k) for k in SETTABLE}, "hotkey": self.cfg.hotkey,
                "providers": providers(self.cfg), "can_speak": self.speaker is not None,
                "voices": list(voices_for()),
                "ready": is_ready(self.cfg)}

    def save_settings(self, msg: dict) -> dict:
        provider = msg.get("provider")
        if not isinstance(provider, str) or not PROVIDER_NAME.fullmatch(provider):
            raise ValueError(f"provider must be a short lowercase name, got {provider!r}")
        if provider == "stt":
            raise ValueError('"stt" is reserved for speech-to-text credentials')
        cfg = self.cfg
        old_microphone = cfg.microphone
        old_speech = (cfg.speak_captions, cfg.speaker_voice)
        old_provider = (cfg.provider or "").strip().lower()
        changes = {  # every field is checked before any of them changes
            "provider": provider,
            "hotkey": _hotkey(msg["hotkey"]) if msg.get("hotkey") else cfg.hotkey,
            "model": (msg.get("model") or "").strip() or None,
            "base_url": _base_url(msg.get("base_url")),
            "mouse_speed": _speed(msg.get("mouse_speed", cfg.mouse_speed), cfg.mouse_speed),
            "confirm_all_actions": bool(msg.get("confirm_all_actions", cfg.confirm_all_actions)),
            "grab_selection": bool(msg.get("grab_selection", cfg.grab_selection)),
            "wake_word": bool(msg.get("wake_word", cfg.wake_word)),
            "instructions": _instructions(msg.get("instructions", cfg.instructions)),
            "microphone": str(msg.get("microphone", cfg.microphone) or "").strip(),
            "speak_captions": bool(msg.get("speak_captions", cfg.speak_captions)),
            "speaker_voice": _voice(msg.get("speaker_voice", cfg.speaker_voice), cfg.speaker_voice),
            "stop_key": _stop_key(msg.get("stop_key", cfg.stop_key)),
            "theme": _theme(msg.get("theme", cfg.theme)),
            "voice_allow_words": _gate_words(msg.get("voice_allow_words", cfg.voice_allow_words)),
            "voice_deny_words": _gate_words(msg.get("voice_deny_words", cfg.voice_deny_words)),
            "gate_threshold": _gate_threshold(msg.get("gate_threshold", cfg.gate_threshold)),
            "llm_vision": bool(msg.get("llm_vision", cfg.llm_vision)),  # the user says this provider reads images
            "decision_images": bool(msg.get("decision_images", cfg.decision_images)),  # Jev with images
            "modelless_actions": bool(msg.get("modelless_actions", cfg.modelless_actions)),  # instant commands
        }
        key = (msg.get("api_key") or "").strip()
        if key and provider not in BACKENDS and not secrets.set_key(provider, key):
            raise RuntimeError(f"Could not save the key for {provider!r} to your credential store")
        for name, value in changes.items():
            setattr(cfg, name, value)
        if cfg.decision_images:
            cfg.llm_vision = False  # Jev with images: the LLM is conversational only, it stops reading the screen
        if self.speaker is not None:
            self.speaker.voice = cfg.speaker_voice
            if not cfg.speak_captions:
                self.hush()
        self.save(self.cfg)
        if old_provider == "magnitude" and provider != "magnitude":
            self.unload_magnitude()  # no Magnitude model left holding VRAM for a provider that is no longer used
        self.emit({"type": "theme", "theme": cfg.theme})
        if (cfg.speak_captions, cfg.speaker_voice) != old_speech:
            live = self.speaker is not None and cfg.speak_captions
            self.emit({"type": "speech", "state": "active" if live else "available", "voice": cfg.speaker_voice})
        self.on_saved(self.cfg)
        if cfg.microphone != old_microphone and self.recording and not self.muted:
            self._end_listening()  # reopen on the newly chosen microphone, no restart needed
            if self.recorder is not None:
                self.recorder.refresh()
            self.listen()
        old, self.agent = self.agent, None  # rebuilt with the new provider
        if not self.running:  # a running task keeps its client until it finishes
            if old is not None:
                getattr(old.client, "close", lambda: None)()
            self.prewarm()
        return {"ready": is_ready(self.cfg)}

    def prewarm(self) -> None:
        """Build the agent now and let a slow client (a CLI server) start before the first task."""
        if self.agent is None and is_ready(self.cfg):
            self.agent = self.make_agent(self)
        warm = getattr(getattr(self.agent, "client", None), "warm", None)
        if warm is not None:
            agent = self.agent
            ahead = lambda: warm(agent.model, agent.messages, agent.toolbox.schemas())  # noqa: E731
            threading.Thread(target=_quietly, args=(ahead,), daemon=True).start()

    def list_models(self, msg: dict) -> list[str]:
        from jevdive.llm import list_cli_models, list_models

        provider = msg.get("provider")
        if provider in BACKENDS:
            return list_cli_models(str(provider))
        explicit = _base_url(msg.get("base_url"))
        active = provider == self.cfg.provider
        if explicit:
            base = explicit
        elif active and self.cfg.base_url:  # the active provider's own endpoint, never another provider's
            base = self.cfg.base_url
        else:
            base = PRESETS[provider][0] if provider in PRESETS else ""
        if not base:
            return []
        # JEVDIVE_API_KEY belongs to the active provider: it never goes to an endpoint typed into the request.
        env = os.environ.get("JEVDIVE_API_KEY") if active and not explicit else None
        if explicit:
            key = (msg.get("api_key") or "").strip()  # only a key typed for this endpoint, never a saved one
        else:
            key = (msg.get("api_key") or "").strip() or env or secrets.get_key(provider) or ""
        return list_models(base, key, str(provider or ""))

    def list_microphones(self, _msg: dict) -> list[str]:
        """Input device names for the settings picker; empty when voice support is missing."""
        try:
            if self.recorder is not None and hasattr(self.recorder, "microphones"):
                return list(self.recorder.microphones())
            from jevdive.voice import input_devices

            return input_devices()
        except Exception:
            log.warning("could not list microphones", exc_info=True)
            return []

    def run_task(self, msg: dict) -> None:
        text = str(msg.get("text", "")).strip()
        if not text:
            return
        self.hush()
        if self.running:  # said or typed mid-task: it steers the task under way
            self.agent.steer(text)
            self.emit({"type": "status", "text": "Got it"})
            return
        if self._route_input(text):
            return
        if self.cfg.decision_images:
            # Jev with images: the decision model reads the screenshot and picks every action, so
            # the LLM vision loop is skipped and the LLM stays conversational (compose, replies).
            # A loop that finds nothing to act on still hands the task to the screenshot agent.
            try:
                self.run_decision({"goal": text, "fallback": "agent"})
                return
            except Exception as error:  # no window or no provider: fall back to the agent, never abort
                log.info("the decision loop could not take the task: %s", error)
        if not is_ready(self.cfg):
            self.emit({"type": "status", "text": "Choose a model in Settings first"})
            self.emit({"type": "finished", "answer": ""})
            return
        if self.agent is None:
            self.agent = self.make_agent(self)
        self.running = True
        self.emit({"type": "working", "on": True})
        context = {k: v for k, v in self.context.items() if k in ("window", "selection")}
        self.context.pop("selection", None)  # only send the selection once
        threading.Thread(target=self._work, args=(text, context), daemon=True).start()

    def _focus_route_target(self, target: str | None) -> None:
        from jevdive import context as ctx, windows

        fallback = self.context.get("handle")
        if target:
            wanted = target.lower().strip()
            try:
                match = next((w for w in windows.enumerate_windows() if wanted in w.title.lower()), None)
                if match:
                    ctx.focus_handle(match.handle)
                    if wanted in (ctx.active_window_title() or "").lower():
                        return
            except Exception:
                log.info("could not focus target window", exc_info=True)
            ctx.focus_handle(fallback)
        elif ctx.jevdive_in_front():
            ctx.focus_handle(fallback)

    def _route_input(self, text: str) -> bool:
        from jevdive import route

        started = time.monotonic()
        route_result = route.classify(text, self.cfg)
        kind = route_result["kind"]
        # Routing telemetry: every input says which road it took and how sure the scorer was.
        # A miss recorded here becomes a row in tests/test_routing_corpus.py.
        self.emit({
            "type": "route",
            "text": text[:200],
            "kind": kind,
            "action_id": route_result.get("action_id") or route_result.get("best_action_id"),
            "target": route_result.get("target"),
            "hint": route_result.get("hint"),
            "needs_target": bool(route_result.get("needs_target")),
            "score": round(float(route_result.get("score") or 0.0), 3),
            "margin": round(float(route_result.get("margin") or 0.0), 3),
            "candidates": list(route_result.get("candidates") or [])[:24],
            "ms": round((time.monotonic() - started) * 1000, 1),
        })
        if kind == "prompt":
            self.write_prompt(route_result["idea"])
            return True
        if kind == "chat":
            # Keep the existing screen answer for phrases the chat matcher also accepts.
            screen = commands.screen_request(text)
            if screen is not None:
                self.ask_screen(screen)
            else:
                self.chat(route_result["text"])
            return True
        if self.cfg.modelless_actions and not self.cfg.confirm_all_actions:
            if kind == "table":
                if route_result.get("answer") is not None:
                    self.respond(route_result["answer"])
                    return True
                target = route_result.get("target")
                if not route_result.get("open_app"):
                    self._focus_route_target(target)
                source = commands._clean(text)
                if target and route_result.get("open_app"):
                    source = "open " + target
                if target and not route_result.get("open_app"):
                    source = re.sub(r"\s+(?:in|on|into)\s+(?:the\s+)?" + re.escape(target) + r"[.!?]*$", "", source, flags=re.I)
                answer = self.quick(source)
                if answer is None and route_result.get("action_id"):
                    action = next((a for a in commands.ACTIONS if a.id == route_result["action_id"]), None)
                    if action is not None:
                        answer = self.quick_action(action)
                if answer is not None:
                    self.respond(answer)
                    return True
            elif kind == "fuzzy":
                # Not sure enough to run by itself: ask the decision model whether the request needs a
                # particular window or field, and only run the table action when it does not.
                hint = route_result.get("hint") or ""
                if hint and self.route_scope(text, hint) == "direct":
                    answer = None
                    action = next((a for a in commands.ACTIONS if a.id == route_result.get("best_action_id")), None)
                    if action is not None and route.target_free(action.steps):
                        self._focus_route_target(route_result.get("target"))
                        answer = self.quick_action(action) or self.quick(text)
                    if answer is not None:
                        self.respond(answer)
                        return True
        # Compatibility for existing screen-answer requests until vision becomes a decision candidate.
        screen = commands.screen_request(text)
        if screen is not None:
            self.ask_screen(screen)
            return True
        return False

    def chat(self, text: str) -> None:
        """Answer or write with the LLM chain, conversationally: no screenshot, no CUA.

        The last turns ride along as context so a follow-up question still knows what was asked.
        """
        from jevdive import composer

        self.emit({"type": "working", "on": True})
        self.emit({"type": "status", "text": "Thinking"})
        self.running = True

        def work() -> None:
            history = "; ".join(f"{turn['role']}: {turn['text']}" for turn in self.chat_history[-CHAT_TURNS:])
            try:
                result = composer.compose(
                    self.cfg,
                    text,
                    system=CHAT_SYSTEM,
                    context=history,
                    context_label="Earlier in this conversation",
                    max_tokens=700,
                    temperature=0.6,
                    on_switch=lambda switch: self.emit({"type": "decision", "phase": "llm_switched", **switch.to_wire()}),
                )
                answer = str(result.get("text") or "").strip()
            except Exception as error:
                answer = f"I could not answer that: {error}"
            else:
                self.chat_history = (self.chat_history + [{"role": "user", "text": text}, {"role": "assistant", "text": answer}])[-24:]
            self.running = False
            self.emit({"type": "working", "on": False})
            drawn = self.respond(answer)
            if self.speaks and answer and drawn == "none":
                self.emit({"type": "overlay", "op": "say", "args": {"text": answer}})
            if self.speaks and answer:
                self.speak(answer)

        threading.Thread(target=work, daemon=True).start()

    def ask_screen(self, request) -> None:
        """Read the screen for the user with the LLM chain: summarize, describe, read, explain, list, translate, extract, ask.

        The screenshot rides along as content parts when a vision provider is configured; the focused
        window's control names are the text context, and they are the whole answer when no provider
        in the chain can see (never a silent text-only guess at a picture nobody looked at).
        """
        from jevdive import composer

        instruction = commands.screen_instruction(request)
        self.emit({"type": "working", "on": True})
        self.emit({"type": "status", "text": "Reading the screen"})
        self.running = True

        def work() -> None:
            image = None
            try:
                from jevdive.screen import capture

                image = capture(self.cfg.screenshot_max_width, grid=False).data_url()
            except Exception as error:  # no screen to show: the window text still answers
                log.info("screen capture failed: %s", error)
            window = self._window_text(limit=4000)
            title = ""
            try:
                from jevdive import context as ctx

                title = ctx.active_window_title() or ""
            except Exception:
                pass
            context = "\n".join(
                part
                for part in (
                    f"Window in front: {title}" if title else "",
                    f"Text of the controls on screen: {window}" if window else "",
                )
                if part
            )
            answer = ""
            try:
                result = composer.compose(
                    self.cfg,
                    instruction,
                    context=context,
                    image=image,
                    max_tokens=700,
                    temperature=0.2,
                    model_vision=self._loaded_model_vision(),
                    on_switch=lambda switch: self.emit({"type": "decision", "phase": "llm_switched", **switch.to_wire()}),
                )
                answer = str(result.get("text") or "").strip()
            except Exception as error:  # no vision provider (or no image): answer from the window text
                if window:
                    try:
                        result = composer.compose(self.cfg, instruction, context=context, max_tokens=700, temperature=0.2)
                        answer = str(result.get("text") or "").strip()
                    except Exception as again:
                        answer = f"I could not read the screen: {again}"
                else:
                    answer = f"I could not read the screen: {error}"
            self.running = False
            self.emit({"type": "working", "on": False})
            drawn = self.respond(answer)
            if self.speaks and answer and drawn == "none":
                self.emit({"type": "overlay", "op": "say", "args": {"text": answer}})
            if self.speaks and answer:
                self.speak(answer)

        threading.Thread(target=work, daemon=True).start()

    def route_scope(self, text: str, hint: str = "") -> str:
        """'direct' (a modelless action may run it) or 'needs-target' (the decision loop picks the window and field)."""
        from jevdive import route_scope

        try:
            return route_scope.decide(self.decision_provider(), text, hint, min_confidence=self.cfg.gate_threshold)
        except Exception as error:  # no decision model: fail closed and let the decision loop take it
            log.info("route scope fell back to needs-target: %s", error)
            return "needs-target"

    def prompt_scope(self, idea: str) -> str:
        """'self' (JevDive writes the requested text) or 'agent' (a prompt for an agent to execute)."""
        from jevdive import prompt_scope

        try:
            return prompt_scope.decide(self.decision_provider(), idea, min_confidence=self.cfg.gate_threshold)
        except Exception as error:  # no decision model: JevDive does the work itself
            log.info("prompt scope fell back to self: %s", error)
            return "self"

    def answer_anchor(self, answer: str):
        """The control or window a reply is about, in screen pixels; None when nothing on screen matches."""
        from jevdive import annotate, elements, windows

        text = str(answer or "").lower()
        if not text:
            return None
        best = None
        if self.reader is not None:
            try:
                screen, handle = elements.primary_screen(), self.context.get("handle")
                listed = (self.reader.read(screen, handle) if handle else self.reader.read(screen)) or []
            except Exception:
                log.info("could not read the controls to anchor an annotation", exc_info=True)
                listed = []
            for el in listed:
                name = str(getattr(el, "name", "") or "").strip()
                if len(name) < 3 or name.lower() not in text:
                    continue
                if best is None or len(name) > len(best.name):
                    best = el
        if best is not None:
            return annotate.Anchor(tuple(int(v) for v in best.rect), best.name)
        try:
            for window in windows.enumerate_windows():
                title = str(window.title or "").strip()
                if len(title) < 3:
                    continue
                if title.lower() in text:
                    return annotate.Anchor((window.left, window.top, window.left + window.width,
                                            window.top + window.height), title)
        except Exception:
            log.info("could not list the windows to anchor an annotation", exc_info=True)
        return None

    def respond(self, answer: str) -> str:
        """Show a finished reply on screen as an annotation instead of printing it in the bar.

        The decision model picks the style (text, point, box, circle, arrow, or none for the bar) and
        JevDive supplies the geometry from the control or window the reply names. Returns the style used;
        "none" means the bar prints the reply.
        """
        annotation = "none"
        if self.cfg.annotate_answers and str(answer or "").strip() and self.overlay is not None:
            try:
                from jevdive import annotate

                anchor = self.answer_anchor(answer)
                style = annotate.decide(self.decision_provider(), answer, anchor,
                                        str(self.context.get("window") or ""))
                annotation = annotate.place(self.overlay, style, answer, anchor)
            except Exception:
                log.info("could not annotate the answer", exc_info=True)
                annotation = "none"
        self.emit({"type": "finished", "answer": answer, "annotation": annotation})
        return annotation

    def write_prompt(self, idea: str) -> None:
        """Write what was asked for: the text itself, or a prompt for an agent when that was the ask."""
        from jevdive import composer

        self.emit({"type": "working", "on": True})
        self.emit({"type": "status", "text": "Writing the prompt"})
        self.running = True

        def work() -> None:
            try:
                scope = self.prompt_scope(idea)
                instruction = PROMPT_WRITER if scope == "agent" else TEXT_WRITER
                self.emit({"type": "status", "text": "Writing the prompt for an agent" if scope == "agent" else "Writing"})
                result = composer.compose(
                    self.cfg,
                    instruction,
                    context=idea,
                    max_tokens=900,
                    temperature=0.5,
                    on_switch=lambda switch: self.emit({"type": "decision", "phase": "provider_switched", **switch.to_wire()}),
                )
                prompt = str(result["text"]).strip()
            except Exception as error:
                self.running = False
                self.emit({"type": "working", "on": False})
                self.emit({"type": "finished", "answer": f"I could not write the prompt: {error}"})
                return
            copied = True
            try:
                import pyperclip

                pyperclip.copy(prompt)
            except Exception:
                copied = False
            typed = self.type_prompt(prompt)
            self.running = False
            self.emit({"type": "working", "on": False})
            written = "the prompt" if scope == "agent" else "it"
            if typed:
                where = str(self.context.get("window") or "").strip() or "the app you were in"
                head = f"Typed {written} into {where}" + (" and copied to your clipboard." if copied else ".")
                self.respond(head)
            elif scope == "agent":
                head = "Prompt ready and copied to your clipboard:" if copied else "Prompt ready:"
                self.emit({"type": "finished", "answer": f"{head}\n\n{prompt}"})
            else:
                head = "Ready and copied to your clipboard:" if copied else "Ready:"
                self.emit({"type": "finished", "answer": f"{head}\n\n{prompt}"})

        threading.Thread(target=work, daemon=True).start()

    def type_prompt(self, prompt: str) -> bool:
        """Type a written prompt into the app the user was working in - never into JevDive's own bar."""
        from jevdive import context as ctx
        from jevdive.actions import Executor

        try:
            if ctx.jevdive_in_front():  # the bar took the keyboard to show the request
                ctx.focus_handle(self.context.get("handle"))
                time.sleep(0.15)
            self.emit({"type": "tool", "text": f"type({len(prompt)} chars)"})
            Executor(self.cfg.mouse_speed).type_text(prompt)
            return True
        except Exception as error:
            log.info("could not type the prompt: %s", error)
            return False

    def _agent_answer(self, text: str, context: dict) -> tuple[str, bool]:
        """Run the screenshot agent for one task: its answer, and whether it failed."""
        if self.agent is None:
            self.agent = self.make_agent(self)
        started = time.monotonic()
        self.captions = []
        log.info("task: %s", private(text))
        try:
            answer = self.agent.run(text, context)
        except Exception as e:
            log.exception("task failed")
            return f"Something went wrong: {e}", True
        log.info("answer after %.1f s: %s", time.monotonic() - started, private(answer))
        return answer, False

    def _work(self, text: str, context: dict) -> None:
        answer, failed = self._agent_answer(text, context)
        self.running = False
        self.emit({"type": "working", "on": False})
        drawn = self.respond(answer)
        stopped = self.agent is not None and self.agent.stop_event.is_set()
        if self.speaks and not failed and not self.running and not stopped:
            last = closing_caption(answer, self.captions)
            if last and drawn == "none":
                self.emit({"type": "overlay", "op": "say", "args": {"text": last}})
            if last:
                self.speak(last)

    @property
    def speaks(self) -> bool:
        return self.speaker is not None and self.cfg.speak_captions

    def speak(self, caption: str) -> None:
        stopped = self.agent is not None and self.agent.stop_event.is_set()
        if self.speaks and not stopped:
            self.captions.append(caption)
            self.speaker.say(caption)

    def preview_voice(self, msg: dict) -> None:
        """The user picks a voice in Settings: let them hear it, saved or not."""
        voice = _voice(msg.get("voice"), self.cfg.speaker_voice)
        if self.speaker is not None:
            self.speaker.preview(voice, lambda state: self.emit({"type": "preview", "voice": voice, "state": state}))

    def hush(self, _msg: dict | None = None) -> None:
        if self.speaker is not None:
            self.speaker.hush()

    def decision_provider(self):
        """The decision model for the closed-candidate loop, from config (with its fallback chain)."""
        from jevdive.decision import build_decision_model

        def switched(switch) -> None:
            from jevdive import decision_tab

            decision_tab.note_failure(switch.from_provider, switch.reason, switch.detail)
            self.emit({"type": "decision", "phase": "provider_switched", **switch.to_wire()})

        model = build_decision_model(self.cfg, on_switch=switched)
        self.emit({"type": "decision", "phase": "provider", "provider": getattr(model, "active_name", getattr(model, "name", "unknown"))})
        return model

    def _on_kev_state(self, state: dict) -> None:
        """Emit the server state and record the port it answers on in the config."""
        self.emit({"type": "kev", **state})
        port = int(state.get("port") or 0) if state.get("state") == "running" else 0
        if port != int(getattr(self.cfg, "kev_port", 0) or 0):
            self.cfg.kev_port = port
            self.save(self.cfg)

    def kev_supervisor(self):
        """The local decision-model server supervisor, created on first use."""
        sup = getattr(self, "_kev", None)
        if sup is None:
            import atexit

            from jevdive.kev_servers import KevSupervisor

            models_dir = self.cfg.kev_models_dir or str(data_dir() / "models" / "kev")
            python = (self.cfg.kev_python or "").strip() or None
            if python is None:
                # the Kev environment Setup builds: Python 3.13 + PyTorch + kev
                candidate = data_dir() / "kev" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
                if candidate.exists():
                    python = str(candidate)
            sup = KevSupervisor(models_dir=models_dir, python=python, on_state=self._on_kev_state)
            self._kev = sup
            atexit.register(sup.shutdown)
            threading.Thread(target=self._kev_watch, daemon=True, name="kev-watch").start()
        return sup

    def _kev_tick(self) -> None:
        """One watchdog tick: a local server that should be running and died is restarted once."""
        sup = getattr(self, "_kev", None)
        if sup is None:
            return
        state = sup.current
        if state.state == "running" and state.process is not None:
            sup.check()

    def _kev_watch(self) -> None:
        """Ask the supervisor once a second, so a killed server shows as restarting/unhealthy."""
        while True:
            time.sleep(1.0)
            try:
                self._kev_tick()
            except Exception:  # a failed tick must never stop the watchdog
                log.exception("the local decision server watchdog tick failed")

    def kev_select(self, msg: dict) -> dict:
        """Start the local decision model asked for (stopping the one that runs)."""
        model = str(msg.get("model") or self.cfg.kev_model or "").strip()
        if not model:
            raise ValueError("model is required (kev-4b, kev-9b, kev-27b, kev-0.8b, cua-s1)")
        supervisor = self.kev_supervisor()
        path = msg.get("path") or None
        if model not in [spec.id for spec in supervisor.models]:
            raise ValueError(f"unknown local decision model {model!r}")

        def work() -> None:  # starting waits for /health, so it never blocks the engine loop
            try:
                supervisor.select(model, path=path)
            except Exception as error:
                self.emit({"type": "kev", "state": "unhealthy", "model": model, "error": str(error)[:300]})
                return
            if self.cfg.kev_model != model:  # the model the user picked last is the one recorded
                self.cfg.kev_model = model
                self.save(self.cfg)

        threading.Thread(target=work, daemon=True).start()
        return {"started": True, "model": model}

    def kev_stop(self, _msg: dict) -> dict:
        supervisor = self.kev_supervisor()
        threading.Thread(target=supervisor.stop, daemon=True).start()
        return {"stopping": True}

    def kev_status(self, _msg: dict) -> dict:
        return self.kev_supervisor().status()

    # -- the Decision Model tab -------------------------------------------------

    def decision_status(self, _msg: dict) -> dict:
        from jevdive import decision_tab

        return {
            "chain": decision_tab.get_chain(self.cfg),
            "providers": decision_tab.provider_rows(self.cfg, self.kev_supervisor()),
            "vram_gb": decision_tab.gpu_vram_gb(),
        }

    def decision_chain_set(self, msg: dict) -> dict:
        from jevdive import decision_tab

        names = msg.get("providers") or []
        if isinstance(names, str):
            names = names.split(",")
        chain = decision_tab.set_chain(self.cfg, names)
        self.save(self.cfg)
        self.emit({"type": "decision", "phase": "chain", "chain": chain})
        return {"chain": chain, "providers": decision_tab.provider_rows(self.cfg, self.kev_supervisor())}

    def decision_test(self, msg: dict) -> dict:
        from jevdive import decision_tab

        result = decision_tab.test_provider(self.cfg, msg.get("provider"))
        self.emit({"type": "decision", "phase": "tested", **result})
        return result

    def kev_models(self, _msg: dict) -> list:
        from jevdive import decision_tab

        return decision_tab.kev_models(self.kev_supervisor())

    def key_set(self, msg: dict) -> dict:
        from jevdive import decision_tab

        provider = str(msg.get("provider") or "").strip().lower()
        if provider not in decision_tab.KEY_NAMES:
            raise ValueError(f"no key is kept for {provider!r} (typesafe, drex, openjev, huggingface)")
        name = decision_tab.KEY_NAMES.get(provider, provider)
        key = str(msg.get("api_key") or "").strip()
        if not secrets.set_key(name, key):
            raise RuntimeError(f"Could not save the key for {provider!r} to your credential store")
        return {"provider": provider, "has_key": bool(key)}

    def hf_search(self, msg: dict) -> list:
        from jevdive import decision_tab

        return decision_tab.search_gguf(str(msg.get("query") or "").strip(), int(msg.get("limit") or 20))

    def hf_files(self, msg: dict) -> list:
        from jevdive import decision_tab

        return decision_tab.gguf_files(str(msg.get("repo") or "").strip(), str(msg.get("revision") or "main"))

    def model_download(self, msg: dict) -> dict:
        from jevdive import decision_tab

        repo = str(msg.get("repo") or "").strip()
        filename = str(msg.get("filename") or "").strip()
        if not repo or not filename:
            raise ValueError("repo and filename are required")
        destination = Path(self.cfg.kev_models_dir) if self.cfg.kev_models_dir else (data_dir() / "models" / "kev")
        # name: save under this file name instead of the repository's own (kev.download uses it
        # so the GGUF lands under the name the Kev supervisor looks for)
        name = str(msg.get("name") or "").strip()
        key = repo + "/" + filename
        download = decision_tab.Download(repo, filename, destination / (name or Path(filename).name))
        self.downloads[key] = download

        def work() -> None:
            def progress(done: int, total: int) -> None:
                download.done, download.total, download.state = done, total or download.total, "downloading"
                self.emit({"type": "download", **download.to_wire()})

            try:
                download.state = "downloading"
                self.emit({"type": "download", **download.to_wire()})
                decision_tab.download_gguf(
                    repo,
                    filename,
                    destination,
                    revision=str(msg.get("revision") or "main"),
                    sha256=str(msg.get("sha256") or ""),
                    name=name,
                    on_progress=progress,
                    cancel=download.cancel,
                )
                download.state = "done"
            except Exception as error:
                download.state = "cancelled" if "cancelled" in str(error).lower() else "error"
                download.error = str(error)[:300]
            self.emit({"type": "download", **download.to_wire()})

        threading.Thread(target=work, daemon=True).start()
        return download.to_wire()

    def kev_download(self, msg: dict) -> dict:
        """The Download button on a local decision model's row: fetch its GGUF into the models folder."""
        model_id = str(msg.get("model") or "").strip()
        if not model_id:
            raise ValueError("model is required (kev-4b, kev-9b, kev-27b)")
        spec = self.kev_supervisor().spec(model_id)
        if not spec.repo or not spec.repo_file:
            raise ValueError(f"{spec.label} has no GGUF to download")
        return self.model_download({"repo": spec.repo, "filename": spec.repo_file, "name": spec.filename})

    def downloads_list(self, _msg: dict) -> list:
        return [download.to_wire() for download in self.downloads.values()]

    def model_download_cancel(self, msg: dict) -> dict:
        key = str(msg.get("repo") or "") + "/" + str(msg.get("filename") or "")
        download = self.downloads.get(key)
        if download is None:
            raise ValueError("that download is not running")
        download.cancel.set()
        return download.to_wire()

    # -- speech to text: the jevdive-stt sidecar ---------------------------------

    def _stt_dir(self) -> Path:
        return Path(self.cfg.stt_models_dir) if self.cfg.stt_models_dir else (data_dir() / "models" / "stt")

    def _stt_installed(self) -> list:
        from jevdive import stt_catalog

        directory = self._stt_dir()
        rows = []
        known: set[str] = set()
        if directory.is_dir():
            for item in stt_catalog.rows():
                files = [f for f in (item.get("files") or []) if f.get("filename") and (directory / f["filename"]).is_file()]
                if not files:
                    continue
                default = (item.get("file") or {}).get("filename")
                chosen = next((f for f in files if f["filename"] == default), files[0])
                rows.append(
                    {
                        "id": item["id"],
                        "name": item["name"],
                        "file": chosen["filename"],
                        "size": chosen.get("size", 0),
                        "streaming": item["streaming"],
                        "custom": False,
                    }
                )
                known.update(f["filename"] for f in files)
        if directory.is_dir():
            for path in sorted(directory.glob("*.gguf")):  # a model found on Hugging Face, not in the catalog
                if path.name not in known and not path.name.endswith(".part"):
                    rows.append(
                        {
                            "id": path.stem,
                            "name": path.stem,
                            "file": path.name,
                            "size": path.stat().st_size,
                            "streaming": None,
                            "custom": True,
                        }
                    )
        return rows

    def stt_status(self, _msg: dict) -> dict:
        from jevdive import stt_sidecar

        sidecar = getattr(self, "_stt", None)
        status = (
            sidecar.status()
            if sidecar is not None
            else {"installed": stt_sidecar.installed(), "running": False, "model": self.cfg.stt_model or "", "exit_code": None, "error": ""}
        )
        status["selected"] = self.cfg.stt_model or ""
        status["models"] = self._stt_installed()
        return status

    def stt_catalog(self, msg: dict) -> list:
        from jevdive import stt_catalog

        return stt_catalog.rows(query=str(msg.get("query") or ""), limit=int(msg.get("limit") or 0))

    def stt_download(self, msg: dict) -> dict:
        from jevdive import decision_tab, stt_catalog

        model_id = str(msg.get("model_id") or "").strip()
        if not model_id:
            raise ValueError("model_id is required")
        file = stt_catalog.file_for(model_id, str(msg.get("quant") or ""))
        item = stt_catalog.model(model_id)
        directory = self._stt_dir()
        key = "stt:" + model_id
        download = decision_tab.Download(item["repository"], file["filename"], directory / file["filename"])
        self.downloads[key] = download

        def work() -> None:
            def progress(done: int, total: int) -> None:
                download.done, download.total, download.state = done, total or download.total, "downloading"
                self.emit({"type": "stt_download", **download.to_wire()})

            try:
                download.state = "downloading"
                self.emit({"type": "stt_download", **download.to_wire()})
                decision_tab.download_gguf(
                    item["repository"],
                    file["filename"],
                    directory,
                    revision=item["revision"],
                    sha256=file["sha256"],
                    on_progress=progress,
                    cancel=download.cancel,
                )
                download.state = "done"
                if not self.cfg.stt_model:
                    self.cfg.stt_model = model_id
                    self.save(self.cfg)
            except Exception as error:
                download.state = "cancelled" if "cancelled" in str(error).lower() else "error"
                download.error = str(error)[:300]
            self.emit({"type": "stt_download", **download.to_wire()})

        threading.Thread(target=work, daemon=True).start()
        return download.to_wire()

    def stt_hf_search(self, msg: dict) -> list:
        from jevdive import stt_hf

        return stt_hf.search(str(msg.get("query") or "").strip(), int(msg.get("limit") or 15))

    def stt_hf_files(self, msg: dict) -> list:
        from jevdive import stt_hf

        repo = str(msg.get("repo") or "").strip()
        if not repo:
            raise ValueError("repo is required")
        return stt_hf.files(repo, str(msg.get("revision") or "main"))

    def stt_hf_download(self, msg: dict) -> dict:
        """Download one GGUF from Hugging Face into the speech models folder, after its header
        says transcribe.cpp can load it: an incompatible file is refused before any bytes move."""
        from jevdive import decision_tab, stt_hf

        repo = str(msg.get("repo") or "").strip()
        filename = str(msg.get("filename") or "").strip()
        if not repo or not filename:
            raise ValueError("repo and filename are required")
        revision = str(msg.get("revision") or "main")
        verdict = stt_hf.probe(repo, filename, revision)
        if not verdict["compatible"]:
            raise ValueError(f"Refused {filename}: {verdict['reason']}")

        from jevdive import stt_catalog

        directory = self._stt_dir()
        name = Path(filename).name
        model_id = stt_catalog.id_for_filename(name) or Path(name).stem  # a catalog file keeps its catalog id
        key = "stt:" + repo + "/" + name
        download = decision_tab.Download(repo, name, directory / name)
        download.total = int(msg.get("size") or 0)
        self.downloads[key] = download

        def work() -> None:
            def progress(done: int, total: int) -> None:
                download.done, download.total, download.state = done, total or download.total, "downloading"
                self.emit({"type": "stt_download", **download.to_wire()})

            try:
                download.state = "downloading"
                self.emit({"type": "stt_download", **download.to_wire()})
                decision_tab.download_gguf(
                    repo,
                    filename,
                    directory,
                    revision=revision,
                    sha256=str(msg.get("sha256") or ""),
                    on_progress=progress,
                    cancel=download.cancel,
                )
                download.state = "done"
                if not self.cfg.stt_model:
                    self.cfg.stt_model = model_id
                    self.save(self.cfg)
            except Exception as error:
                download.state = "cancelled" if "cancelled" in str(error).lower() else "error"
                download.error = str(error)[:300]
            self.emit({"type": "stt_download", **download.to_wire()})

        threading.Thread(target=work, daemon=True).start()
        return {"repo": repo, "filename": name, "model_id": model_id, "architecture": verdict["architecture"], **download.to_wire()}

    def stt_start(self, msg: dict) -> dict:
        import atexit

        from jevdive import stt_sidecar

        model = str(msg.get("model") or self.cfg.stt_model or "").strip()
        if not model:
            raise ValueError("model is required")
        previous = getattr(self, "_stt", None)
        if previous is not None:
            previous.stop()

        # the sidecar's own default model dir is stale (joins <localappdata>/JevDive, not
        # JevDiveData), so the engine always hands it the directory it downloads into
        sidecar = stt_sidecar.Sidecar(
            model,
            on_event=self._stt_event,
            binary_path=msg.get("binary") or None,
            extra_args=("--models-dir", str(self._stt_dir())),
        )
        sidecar.start()
        self._stt = sidecar
        self.muted = False
        self.cfg.stt_model = model
        self.save(self.cfg)
        atexit.register(sidecar.stop)
        self.emit({"type": "recording", "on": True})  # the bar shows the mic on while the sidecar listens
        return sidecar.status()

    def _stt_event(self, event: dict) -> None:
        """One jevdive-stt event: a partial drives the decision loop at once, a final settles it."""
        if self.muted:
            return  # the mic button: the sidecar keeps running and what it hears is ignored
        kind = str(event.get("type") or "")
        payload = {key: value for key, value in event.items() if key != "type"}
        self.emit({"type": "stt", "event": kind, **payload})
        if kind not in ("partial", "final"):
            return
        text = str(event.get("text") or "").strip()
        if not text:
            return
        self.live_seq += 1
        self.live_transcript = {"text": text, "partial": kind == "partial", "seq": self.live_seq}
        if self._voice_gate_open:
            if kind == "partial":
                self._voice_gate_heard = True  # speech that began while the prompt is open
            elif self._voice_gate_heard:  # a final whose partial began before the prompt never approves
                allow = (*ALLOW_WORDS, *_gate_list(self.cfg.voice_allow_words))
                deny = (*DENY_WORDS, *_gate_list(self.cfg.voice_deny_words))
                verdict = voice_verdict(text, allow, deny)
                if verdict is not None:
                    self._voice_gate_open = False
                    self._voice_gate_heard = False
                    self.emit({"type": "status", "text": f"Voice answered: {text}"})
                    self.confirm_answer({"ok": verdict})
                return
        gate_done = False
        if kind == "final":
            self._remember_speech(text)
        # The conversational context gate: one closed choice before the main loop, whenever
        # the mic is listening and wake-word mode is off. Answers to our own prompts bypass it.
        if kind == "final" and not self.cfg.wake_word and not self.asking:
            if self.gate_pending is not None:
                pending = self.gate_pending
                if time.monotonic() <= pending["until"]:
                    verdict = voice_verdict(
                        text,
                        (*ALLOW_WORDS, *_gate_list(self.cfg.voice_allow_words)),
                        (*DENY_WORDS, *_gate_list(self.cfg.voice_deny_words)),
                    )
                    if verdict is None:
                        return  # still waiting for yes or no
                    self.gate_pending = None
                    if not verdict:
                        self.emit({"type": "transcript", "text": text, "muted": True})
                        return
                    text = pending["text"]
                    gate_done = True
                    self.live_seq += 1
                    self.live_transcript = {"text": text, "partial": False, "seq": self.live_seq}
                    self.emit({"type": "transcript", "text": text})
                else:
                    self.gate_pending = None
            if not gate_done and not (self.decision_running or self.running):
                result = self._gate(text)
                verdict_name = result.get("verdict")
                if verdict_name == "side-conversation":
                    self.emit({"type": "transcript", "text": text, "muted": True})
                    return
                if verdict_name == "unclear":
                    self.gate_pending = {"text": text, "until": time.monotonic() + 10.0}
                    self.speak("Did you mean me?")
                    self.emit({"type": "status", "text": "Did you mean me?"})
                    return
                text = str(result.get("text") or text)
        if self.cfg.wake_word and not self.decision_running and time.monotonic() > self.awake_until:
            match = WAKE.match(text)
            if match is None:  # not said to JevDive
                return
            text = match.group(1).strip()
            if not text or CHATTER.match(text):  # the wake word alone, or just a hello: answer out loud
                self.wake()
                self.emit({"type": "summon", "label": ""})
                if kind == "final":  # a partial is still moving: only the final is answered
                    self.jev_reply(text)
                return
            self.live_transcript = {"text": text, "partial": kind == "partial", "seq": self.live_seq}
        if self.decision_running or self.running:
            return  # the running loop picks the new text up through live_update
        if kind == "partial" and not self.cfg.wake_word and not self.call_active:
            return  # the gate decides on the final; a partial only shows in the bar
        if kind == "final" and self._route_input(text):
            return
        if kind == "partial":
            from jevdive import route

            candidate = route.classify(text, self.cfg)
            if candidate["kind"] == "table" and candidate.get("action_id"):
                return  # wait for the final before executing a fixed shortcut
        try:
            self.run_decision({"goal": text})
        except Exception as error:  # nothing to act on yet (no window, provider not set): the final will try again
            log.info("speech did not start a decision: %s", error)

    def _quick_open(self, text: str) -> str | None:
        """Spoken app launch: opened here, since the decision loop only picks from the focused window's controls."""
        from jevdive.actions import Executor
        from jevdive.apps import quick_open

        if self.cfg.confirm_all_actions:
            return None
        hit = quick_open(commands._clean(text))
        if hit is None:
            return None
        name, program = hit
        self.emit({"type": "tool", "text": f"open({name})"})
        try:
            Executor(self.cfg.mouse_speed).open(program)
        except Exception as error:
            return f"Could not open {name}: {error}"
        return f"Opened {name}."

    def _remember_speech(self, text: str) -> None:
        """Keep the last ~30 s of speech for the context gate."""
        now = time.monotonic()
        self.rolling_speech = [(at, said) for at, said in self.rolling_speech if now - at <= 30.0]
        self.rolling_speech.append((now, text))

    def _window_text(self, limit: int = 600) -> str:
        """The focused window's control names through UI Automation, when it can be read."""
        try:
            from jevdive import context as ctx
            from jevdive.elements import Reader, primary_screen

            reader = Reader()
            elements = reader.read(primary_screen(), hwnd=ctx.foreground_handle())
            names = [element.name for element in elements if element.name]
            return "; ".join(names)[:limit]
        except Exception:
            return ""

    # -- answering being addressed, with no task ----------------------------------

    def jev_reply(self, text: str = "") -> None:
        """Say something back when JevDive is addressed with no task.

        The LLM writes the line (never the decision loop: this turn asks for nothing on the
        computer). It runs on its own thread so the engine keeps handling stdin while the chain
        answers, and every failure still arrives as a `jev_reply` event.
        """
        threading.Thread(target=self._jev_reply, args=(text,), name="jev-reply", daemon=True).start()

    def _jev_reply(self, text: str) -> None:
        try:
            from jevdive import composer

            result = composer.compose(
                self.cfg,
                _reply_instruction(text),
                context=self._reply_context(),
                max_tokens=REPLY_TOKENS,
            )
            reply = str(result.get("text") or "").strip()
        except Exception as error:  # a provider failure is a friendly line, never an exception
            log.info("no reply to being addressed: %s", error)
            self.emit({"type": "jev_reply", "ok": False, "text": REPLY_FALLBACK})
            self.speak(REPLY_FALLBACK)
            return
        if not reply:
            self.emit({"type": "jev_reply", "ok": False, "text": REPLY_FALLBACK})
            self.speak(REPLY_FALLBACK)
            return
        self.emit({"type": "jev_reply", "ok": True, "text": reply, "provider": str(result.get("provider") or "")})
        # shown on screen the way every other spoken line is, then said
        self.emit({"type": "overlay", "op": "say", "args": {"text": reply}})
        self.speak(reply)

    def _reply_context(self) -> str:
        """What the turn is grounded in: the last sentences heard and the window in front."""
        parts: list[str] = []
        recent = [said for _at, said in self.rolling_speech[-REPLY_SPEECH_LINES:]]
        if recent:
            parts.append("Recent speech: " + " | ".join(recent))
        try:
            from jevdive import context as ctx

            title = ctx.active_window_title()
        except Exception:
            title = None
        if title:
            parts.append(f"Window in front: {title}")
        if self.call_goal:
            parts.append(f"Task being discussed: {self.call_goal}")
        return "\n".join(parts)[:2000]

    def _gate(self, text: str) -> dict:
        """Ask the decision chain: command, side-conversation or unclear."""
        from jevdive import context as ctx
        from jevdive import gate as gate_mod

        try:
            model = self.decision_provider()
            context = {
                "transcript": gate_mod.rolling(self.rolling_speech, window=gate_mod.WINDOW_SECONDS),
                "window": ctx.active_window_title(),
                "window_text": self._window_text(),
                "goal": self.call_goal or "",
                "actions": ", ".join(f"{item.get('selected_id')}:{item.get('outcome')}" for item in self.call_history[-4:]),
            }
            result = gate_mod.decide(model, text, context, min_confidence=self.cfg.gate_threshold)
        except Exception as error:  # a gate provider failure resolves to unclear
            result = {"verdict": "unclear", "confidence": None, "error": str(error)[:200]}
        self.emit({"type": "gate", **{key: value for key, value in result.items() if key != "text"}})
        return result

    # -- speaking back (the Kokoro voice, installed and swapped from Settings, no restart) -------------

    def speech_status(self, _msg: dict) -> dict:
        """Everything the Speaking back page needs: is it installed, how big, where, which voice."""
        from jevdive import speech

        installed = speech.kokoro_available()
        speaker = self.speaker
        return {
            "installed": installed,
            "model": speech.SPEECH_MODEL,
            "note": speech.SPEECH_MODEL_NOTE,
            "hardware": speech.hardware_note(),
            "bytes": speech.disk_bytes(),
            "total": speech.total_bytes(),
            "ready": speech.downloaded(),
            "dir": str(speech.model_dir()),
            "voice": self.cfg.speaker_voice,
            "voices": len(speech.voice_pack()),
            "state": "active" if speaker is not None else ("error" if installed else "missing"),
            "hushed": not self.cfg.speak_captions,
            "error": "" if installed else "the speaking extra is not installed",
        }

    def speech_install(self, _msg: dict) -> dict:
        """Download Kokoro (≈350 MB, once), then start it: the voice is live when this finishes."""
        from jevdive import speech

        if self._speech_installing:
            return {"started": False, "already": True}
        self._speech_installing = True
        self._speech_stop = threading.Event()

        def tell(**data: Any) -> None:
            self.emit({"type": "speech_install", "model": speech.SPEECH_MODEL, **data})

        def work() -> None:
            try:
                tell(state="downloading", file="", done=0, total=speech.total_bytes())
                speech.install(
                    lambda name, done, total: tell(state="downloading", file=name, done=done, total=total),
                    lambda: not self._speech_stop.is_set(),
                )
                tell(state="installing", file="", done=0, total=0)  # unpacked: the model loads next
                if self._speak_up():
                    self.speaker.warm()
                    tell(state="done", file="", done=speech.disk_bytes(), total=speech.total_bytes())
                    self.emit({"type": "speech", "state": "active", "voice": self.cfg.speaker_voice})
                else:
                    tell(state="error", file="", done=0, total=0, error="Kokoro downloaded but the speaking extra did not import")
            except Exception as error:
                log.warning("the speech model did not install", exc_info=True)
                tell(state="error", file="", done=0, total=0, error=str(error)[:300])
            finally:
                self._speech_installing = False

        threading.Thread(target=work, daemon=True).start()
        return {"started": True}

    def speech_voices(self, _msg: dict) -> dict:
        """Every voice the installed pack carries, and which one is in use."""
        from jevdive import speech

        return {"voice": self.cfg.speaker_voice, "voices": speech.voice_rows()}

    def speech_use(self, msg: dict) -> dict:
        """Make this voice the one JevDive speaks with, now: config saved, model reloaded, Settings hears it."""
        voice = _voice(msg.get("voice"), self.cfg.speaker_voice)
        self.cfg.speaker_voice = voice
        self.save(self.cfg)
        if self.speaker is None:
            self._speak_up()
        if self.speaker is None:
            raise RuntimeError("Speaking back is not set up yet: install the voice first")
        self.speaker.restart(voice, lambda state: self.emit({"type": "speech", "state": state, "voice": voice}))
        return {"voice": voice}

    def _speak_up(self) -> bool:
        """Have a live voice now (after an install, or a first use): no restart of JevDive needed."""
        if self.speaker is None:
            self.speaker = make_speaker(self.cfg)
        if self.speaker is not None and self.recorder is not None:
            self.recorder.deaf = lambda: self.speaker.speaking  # the microphone ignores JevDive's own voice
        return self.speaker is not None

    def live_update(self) -> dict | None:
        """What the decision runner polls for live speech text."""
        return self.live_transcript


    def call_start(self, _msg: dict) -> dict:
        """Open a call: it stays open until the keybind, Esc-Esc or Stop ends it."""
        if self.call_active:
            return {"on": True}
        self.call_active = True
        self.call_history = []
        self.call_goal = ""
        self.muted = False
        self.emit({"type": "call", "on": True})
        if not self.recording:
            self.listen()
        return {"on": True}

    def call_stop(self, _msg: dict) -> dict:
        """End the call: the loop stops, the history is cleared, the bar goes back to idle."""
        was = self.call_active
        self.call_active = False
        self.call_history = []
        self.call_goal = ""
        if self.decision_running:
            self.decision_stop.set()
            self._confirm_ok = False
            self._confirm.set()
        if was:
            self.emit({"type": "call", "on": False})
        return {"on": False}

    def call_status(self, _msg: dict) -> dict:
        return {"on": self.call_active, "goal": self.call_goal, "history": len(self.call_history)}

    def stt_stop(self, _msg: dict) -> dict:
        sidecar = getattr(self, "_stt", None)
        if sidecar is not None:
            sidecar.stop()
        return {"running": False}

    def stt_select(self, msg: dict) -> dict:
        model = str(msg.get("model") or "").strip()
        if not model:
            raise ValueError("model is required")
        sidecar = getattr(self, "_stt", None)
        if sidecar is None or not sidecar.running():
            return self.stt_start(msg)
        sent = sidecar.select_model(model)
        self.cfg.stt_model = model
        self.save(self.cfg)
        self.emit({"type": "stt_status", "running": True, "model": model, "selected": model})
        return {"selected": model, "sent": sent}

    def _stt_running(self) -> bool:
        """True while the jevdive-stt sidecar is up: it is the app's ear for as long as it runs."""
        sidecar = getattr(self, "_stt", None)
        return bool(sidecar is not None and sidecar.running())

    def listening(self) -> bool:
        """Whether JevDive is hearing the user: the in-process recorder or the sidecar, and not muted."""
        if self.muted:
            return False
        return bool(self.recording or self._stt_running())

    def stt_autostart(self) -> dict:
        """Bring the speech sidecar up as the app starts: the chosen model, or the first one downloaded.

        The Voice & STT tab has no Start and no Stop: the sidecar runs for as long as the app does,
        and the user only swaps models (stt.select) and voices.
        """
        if self._stt_running():
            return {"started": False, "running": True, "model": self.cfg.stt_model}
        model = (self.cfg.stt_model or "").strip()
        if not model:
            installed = self._stt_installed()
            model = str(installed[0].get("id") or "") if installed else ""
        if not model:
            return {"started": False, "running": False, "reason": "no speech model downloaded yet"}
        try:
            status = self.stt_start({"model": model})
        except Exception as error:  # no sidecar binary, or a model the sidecar refused
            log.warning("the speech sidecar did not start: %s", error)
            self.emit({"type": "status", "text": f"The speech model did not start: {error}"[:300]})
            return {"started": False, "running": False, "error": str(error)[:200]}
        self.emit({"type": "stt_status", "running": True, "model": model, "selected": model})
        return {"started": True, "running": True, "model": model, **status}

    # -- the Magnitude panel in the LLM tab -------------------------------------

    def magnitude_status(self, _msg: dict) -> dict:
        from jevdive import magnitude_tab

        supervisor = self.kev_supervisor()
        state = supervisor.status()
        used = 0.0
        if state.get("state") == "running" and state.get("model"):
            for spec in supervisor.models:
                if spec.id == state["model"]:
                    used = spec.min_vram_gb
        return magnitude_tab.status(used)

    def magnitude_explore(self, _msg: dict) -> list:
        from jevdive import magnitude_tab

        return magnitude_tab.explore_rows()

    def magnitude_installed(self, _msg: dict) -> list:
        from jevdive import magnitude_tab

        return magnitude_tab.installed_rows()

    def magnitude_plan(self, msg: dict) -> dict:
        from jevdive import magnitude_tab

        return magnitude_tab.load_plan(str(msg.get("model_id") or ""))

    def magnitude_pull(self, msg: dict) -> dict:
        from jevdive import magnitude

        model_id = str(msg.get("model_id") or "").strip()
        if not model_id:
            raise ValueError("model_id is required")
        drafter = str(msg.get("drafter") or "auto")

        def progress(item: dict) -> None:
            state = item.get("state") or {}
            self.emit({
                "type": "magnitude", "state": "downloading", "model": model_id,
                "text": magnitude.download_summary(item),
                "done": int(state.get("completedBytes") or 0), "total": int(state.get("totalBytes") or 0),
            })

        def work() -> None:
            try:
                magnitude.pull(model_id, drafter=drafter, progress=progress)
                self.emit({"type": "magnitude", "state": "downloaded", "model": model_id, "text": f"{model_id} is downloaded; loading it"})
            except Exception as error:
                self.emit({"type": "magnitude", "state": "error", "model": model_id, "text": str(error)[:300]})
                return
            try:
                magnitude.load_model(model_id, progress=self._mag_progress(model_id))
            except Exception as error:
                self.emit({"type": "magnitude", "state": "error", "model": model_id,
                           "text": f"downloaded, but it did not load: {error}"[:300]})
                return
            self.cfg.model = model_id
            self.save(self.cfg)
            self.emit({"type": "magnitude", "state": "done", "model": model_id, "text": f"{model_id} is loaded"})

        threading.Thread(target=work, daemon=True).start()
        return {"started": True, "model": model_id}

    def _mag_progress(self, model_id: str):
        """The loading events for one model: stage, fraction and a NN% line for its card."""
        leaf = model_id.split("/")[-1] or model_id

        def progress(item: dict) -> None:
            fraction = max(0.0, min(1.0, float(item.get("fraction") or 0.0)))
            stage = str(item.get("stage") or "loading").replace("_", " ")
            percent = round(fraction * 100)
            self.emit({
                "type": "magnitude", "state": "loading", "model": model_id, "stage": stage,
                "fraction": round(fraction, 3), "percent": percent,
                "text": f"Loading {leaf} \u00b7 {stage} {percent}%",
            })

        return progress

    def magnitude_load(self, msg: dict) -> dict:
        """Load an installed Magnitude model now and make it the local provider's model."""
        from jevdive import magnitude

        model_id = str(msg.get("model_id") or "").strip()
        if not model_id:
            raise ValueError("model_id is required")

        def work() -> None:
            leaf = model_id.split("/")[-1] or model_id
            try:
                self.emit({"type": "magnitude", "state": "loading", "model": model_id, "stage": "queued",
                           "fraction": 0.0, "percent": 0, "text": f"Loading {leaf} \u00b7 queued 0%"})
                magnitude.load_model(model_id, progress=self._mag_progress(model_id))
            except Exception as error:
                self.emit({"type": "magnitude", "state": "error", "model": model_id, "text": str(error)[:300]})
                return
            self.cfg.model = model_id
            self.save(self.cfg)
            self.emit({"type": "magnitude", "state": "loaded", "model": model_id})

        threading.Thread(target=work, daemon=True).start()
        return {"started": True, "model": model_id}

    def magnitude_recommend(self, msg: dict) -> dict:
        """The models that fit this PC: the snapshot on disk at once, a fresh scan behind it.

        `vision` is the LLM tab's view - models that read images AND pair with a drafter. The
        reply carries `cached`/`seed`/`scanning`; when the scan finishes it writes the new
        snapshot and emits a `magnitude` `assessed` event, so the page redraws with fresh data
        instead of the tab waiting on the engine's assessment.
        """
        from jevdive import magnitude_tab

        return magnitude_tab.recommend(vision=bool(msg.get("vision")), emit=self.emit)

    def unload_magnitude(self) -> None:
        """Stop a Magnitude model the user would otherwise leave loaded after switching provider."""
        from jevdive import magnitude_tab

        def work() -> None:
            try:
                result = magnitude_tab.stop_instance()
            except Exception as error:
                self.emit({"type": "magnitude", "state": "error", "text": str(error)[:300]})
                return
            if result.get("stopped"):
                self.emit({"type": "magnitude", "state": "stopped", "text": "Magnitude model unloaded"})

        threading.Thread(target=work, daemon=True).start()

    def magnitude_stop(self, _msg: dict) -> dict:
        from jevdive import magnitude_tab

        return magnitude_tab.stop_instance()

    def magnitude_start(self, _msg: dict) -> dict:
        from jevdive import magnitude

        try:
            base, _proc = magnitude.ensure_engine()
            return {"ok": True, "base_url": base}
        except Exception as error:
            return {"ok": False, "error": str(error)[:300]}

    def run_decision(self, msg: dict) -> dict:
        """Run one closed-candidate decision task on a window through cua-driver."""
        goal = str(msg.get("goal") or msg.get("text") or "").strip()
        if not goal:
            raise ValueError("goal is required")
        opened = self._quick_open(goal) if self.cfg.modelless_actions else None
        if opened is not None:
            self.respond(opened)
            self.speak(opened)
            return {"ok": True, "answer": opened}
        if self.decision_running:
            raise ValueError("a decision task is already running")
        from jevdive import context as ctx

        window = int(msg.get("window_id") or 0) or 0
        pid = int(msg.get("pid") or 0) or 0
        if not window:
            window, pid = self._decision_target(goal)
        if not pid:
            pid = ctx.window_process(window) or 0
        if not pid or not window:
            raise ValueError("No window to work on: pass pid and window_id, or focus the window first")
        self.decision_provider()  # validate the provider before announcing a run
        self.decision_stop.clear()
        self.decision_running = True
        self.emit({"type": "working", "on": True})
        # "agent": this task was spoken or typed, so a loop that finds nothing to act on falls back to
        # the screenshot agent instead of answering "I did not find anything to act on."
        fallback = str(msg.get("fallback") or "") == "agent"
        threading.Thread(target=self._decision_work, args=(goal, pid, window, fallback), daemon=True).start()
        return {"started": True, "pid": pid, "window_id": window}

    def _decision_target(self, goal: str) -> tuple[int, int]:
        """The window a task works on, CUA-first: the open app the goal names, else the window the user was in.

        JevDive's own bar takes the keyboard to show the transcript, and its window has no controls to
        act on, so a task aimed at whatever is in front finds nothing. The OS window list is asked
        first: a window whose title carries a word of the goal wins (a longer word counts for more, so
        "notepad" beats "new"), then the window remembered when the user summoned JevDive, then the
        foreground window.
        """
        from jevdive import context as ctx
        from jevdive import windows as win

        front = ctx.foreground_handle() or 0
        try:
            from jevdive.decision.runner import _words

            wanted = _words(goal)
        except Exception:
            wanted = set()
        best: tuple[int, int, int] | None = None  # (score, handle, pid)
        try:
            for found in win.enumerate_windows():
                title = found.title.lower()
                score = sum(len(word) for word in wanted if word in title)
                if not score:
                    continue
                if found.handle == front:
                    score += 1  # the user's own window breaks a tie
                if best is None or score > best[0]:
                    best = (score, found.handle, found.pid)
        except Exception:
            log.info("could not enumerate windows for the decision target", exc_info=True)
        if best is not None:
            log.info("decision target: window %s (pid %s) named by the goal", best[1], best[2])
            return best[1], best[2]
        if front and ctx.jevdive_in_front():
            remembered = int(self.context.get("handle") or 0)
            pid = ctx.window_process(remembered) or 0
            if remembered and pid:
                log.info("decision target: the window the user was in (%s)", remembered)
                return remembered, pid
        if front:
            return front, ctx.window_process(front) or 0
        return 0, 0

    def _decision_work(self, goal: str, pid: int, window: int, fallback: bool = False) -> None:
        from jevdive.decision import DecisionRunner, Driver

        def shot() -> bytes:
            """The screen as JPEG for one step: Jev with images reads it alongside the candidates."""
            from jevdive.screen import capture

            return capture(self.cfg.screenshot_max_width, grid=False).jpeg()

        from jevdive import apps as app_finder
        from jevdive import context as ctx
        from jevdive.actions import Executor

        def press_keys(keys: list[str]) -> None:
            """A key action from the table: the shortcut goes to the window the task is working on."""
            ctx.focus_handle(window)
            Executor(self.cfg.mouse_speed).press(list(keys))

        def start_app(target: str | list[str]) -> None:
            Executor(self.cfg.mouse_speed).start(target)

        def look() -> bytes:
            """The image for a look-at-screen decision: whatever the screen holds right now."""
            return shot()

        answer = ""
        try:
            model = self.decision_provider()
            escalate = None
            if is_ready(self.cfg):  # Jev could not pick: the LLM chain (System 2) chooses from the same table
                from jevdive.decision.escalate import Escalation

                escalate = Escalation(
                    self.cfg,
                    on_switch=lambda switch: self.emit({"type": "decision", "phase": "llm_switched", **switch.to_wire()}),
                    model_vision=self._loaded_model_vision(),
                ).ask
            trace = None
            try:
                from jevdive.decision.trace import JsonlTrace

                trace = JsonlTrace(data_dir() / "traces" / f"decision-{time.strftime('%Y%m%d-%H%M%S')}.jsonl")
            except Exception:  # a trace must never stop a task
                trace = None
            with Driver() as driver:
                runner = DecisionRunner(
                    driver,
                    model,
                    on_event=lambda event: self.emit({"type": "decision", **event}),
                    confirm=lambda text: self.ask(text),
                    should_stop=self.decision_stop.is_set,
                    min_score=self.cfg.decision_min_score,
                    min_margin=self.cfg.decision_min_margin,
                    max_steps=self.cfg.decision_max_steps,
                    compose=self.compose_text,
                    review=self.ask_text,
                    live=self.live_update,
                    capture=shot if self.cfg.decision_images else None,
                    escalate=escalate,
                    trace=trace,
                    press=press_keys,
                    start=start_app,
                    apps=app_finder.find,
                    screen=look,
                )
                result = runner.run(goal, pid, window, history=self.call_history if self.call_active else None)
                if result.outcome == "need_screen":
                    # The decision model asked to look at the screen: capture it and decide again with the image.
                    image = runner.capture_screen()
                    if image is not None:
                        self.emit({"type": "decision", "phase": "screen_reask"})
                        result = runner.run(goal, pid, window, history=result.history, with_screen=True)
            if self.call_active:  # a call keeps the goal and the CUA history for the next utterance
                self.call_history = list(result.history)
                self.call_goal = goal
            self.emit({"type": "decision", "phase": "done", **result.to_wire()})
            answer = _decision_answer(result)
            if result.outcome in ("abstained", "error") and fallback and is_ready(self.cfg):
                # CUA first, screenshots after: the accessibility tree offered nothing to act on (or the
                # decision model did not answer), so the screenshot agent looks at the whole desktop
                # before JevDive gives up on the task.
                why = (
                    "the accessibility tree offered nothing to act on"
                    if result.outcome == "abstained"
                    else f"the decision model did not answer ({result.detail})"
                )
                self.emit({"type": "decision", "phase": "vision_fallback", "detail": why})
                log.info("decision loop could not finish the task: falling back to the screenshot agent (%s)", why)
                self.decision_running = False
                context = {k: v for k, v in self.context.items() if k in ("window", "selection")}
                self.context.pop("selection", None)
                answer, _failed = self._agent_answer(goal, context)
            self.emit({"type": "status", "text": answer})
        except Exception as error:
            log.exception("decision task failed")
            answer = f"The decision loop stopped: {error}"
            self.emit({"type": "error", "text": answer})
        finally:
            self.decision_running = False
            self.emit({"type": "working", "on": False})
            self.respond(answer)

    def compose_text(self, goal: str, history: list[dict[str, str]]) -> str:
        """The type-text candidate's text: the LLM chain writes it, nothing else."""
        from jevdive.composer import compose

        context = "; ".join(f"{item.get('selected_id')}: {item.get('outcome')}" for item in history[-4:])
        result = compose(
            self.cfg,
            goal,
            context=context,
            on_switch=lambda switch: self.emit({"type": "decision", "phase": "llm_switched", **switch.to_wire()}),
        )
        return str(result.get("text") or "")

    def llm_status(self, _msg: dict) -> dict:
        """The text composer's chain (the active provider first) and every provider it may name."""
        from jevdive import composer

        return {
            "chain": composer.provider_names(self.cfg),
            "entries": self._llm_entries(),
            "choices": self._vision_choices(),
            "active": (self.cfg.provider or "").strip().lower(),
            "vision": self._llm_vision_state(),
        }

    def _llm_entries(self) -> list[dict]:
        from jevdive import composer

        return [{"provider": step.provider, "model": step.model} for step in composer.chain_entries(self.cfg)]

    def llm_chain_set(self, msg: dict) -> dict:
        from jevdive import composer

        names = msg.get("providers") or []
        if isinstance(names, str):
            names = names.split(",")
        chain = composer.set_chain(self.cfg, names)
        self.save(self.cfg)
        self.emit({"type": "llm", "phase": "chain", "chain": chain})
        return {
            "chain": chain,
            "entries": self._llm_entries(),
            "choices": self._vision_choices(),
            "active": (self.cfg.provider or "").strip().lower(),
            "vision": self._llm_vision_state(),
        }

    def llm_vision(self, _msg: dict) -> dict:
        """Whether the active LLM reads images - the LLM tab is the vision planner, so it must."""
        return self._llm_vision_state()

    def _llm_vision_state(self) -> dict:
        """The active provider's vision verdict in the shape the LLM tab badges."""
        from jevdive.llm import vision_state

        provider = (self.cfg.provider or "").strip().lower()
        capable, reason = vision_state(self.cfg, provider=provider, model_vision=self._loaded_model_vision())
        return {"provider": provider, "model": self.cfg.model or "", "capable": capable, "reason": reason}

    def _vision_choices(self) -> list[str]:
        """Chain names that read images: a text-only provider is never offered for the text chain."""
        from jevdive import composer
        from jevdive.llm import vision_state

        if self.cfg.decision_images:  # Jev reads the screen: the LLM is conversational, so any provider fits
            return list(composer.chain_choices(self.cfg))
        active = (self.cfg.provider or "").strip().lower()
        loaded = self._loaded_model_vision()
        kept: list[str] = []
        for name in composer.chain_choices(self.cfg):
            # the loaded model only speaks for the provider it is loaded under
            capable, _reason = vision_state(self.cfg, provider=name, model_vision=(loaded if name == active else None))
            if capable:
                kept.append(name)
        return kept

    def _loaded_model_vision(self) -> bool | None:
        """What the model Magnitude has loaded says about vision; None when nothing is loaded."""
        from jevdive import magnitude, magnitude_tab

        try:
            items = magnitude.instances()
            loaded = [str(item.get("modelId") or "") for item in items if isinstance(item, dict)]
            if not loaded:
                return None
            row = magnitude_tab.assessments_by_id().get(loaded[0]) or {}
        except Exception:  # the engine being down is not a reason to fail a status query
            return None
        return bool(row.get("vision")) if row else None

    def llm_compose(self, msg: dict) -> dict:
        """System 2 from a picture: the LLM chain reads the image and writes the plan text."""
        from jevdive import composer

        instruction = str(msg.get("instruction") or "").strip()
        if not instruction:
            raise ValueError("instruction is required")
        context = str(msg.get("context") or "")
        image = str(msg.get("image") or "") or None  # a data URL; the capability is checked before sending
        max_tokens = int(msg.get("max_tokens") or 400)

        def work() -> None:
            self.emit({"type": "llm", "phase": "composing", "vision": bool(image)})
            try:
                result = composer.compose(
                    self.cfg,
                    instruction,
                    context=context,
                    image=image,
                    max_tokens=max_tokens,
                    model_vision=self._loaded_model_vision(),
                    on_switch=lambda switch: self.emit({"type": "llm", "phase": "switched", **switch.to_wire()}),
                )
            except Exception as error:  # a text-only provider lands here with its name in the message
                self.emit({"type": "llm", "phase": "compose_error", "text": str(error)[:300]})
                return
            self.emit(
                {
                    "type": "llm",
                    "phase": "composed",
                    "text": result["text"],
                    "provider": result["provider"],
                    "model": result["model"],
                    "ms": result["ms"],
                    "switches": result["switches"],
                }
            )

        threading.Thread(target=work, daemon=True).start()
        return {"started": True}

    def ask_text(self, text: str) -> str | None:
        """The Allow gate for composed text: show it, let the user edit it, None when denied."""
        self._confirm.clear()
        self._confirm_ok = False
        self._confirm_text = None
        self.asking = True
        self._voice_gate_open = True
        self._voice_gate_heard = False
        self.emit({"type": "confirm", "text": "Type this text into the focused field?", "editable": True, "draft": text})
        try:
            self._confirm.wait(CONFIRM_TIMEOUT)
        finally:
            self.asking = False
            self._voice_gate_open = False
        if not (self._confirm_ok and not (self.agent and self.agent.stop_event.is_set())):
            return None
        return self._confirm_text if self._confirm_text is not None else text

    def stop(self, msg: dict) -> None:
        if self.call_active:
            self.call_stop({})
        if self.decision_running:
            self.decision_stop.set()
            self._confirm_ok = False
            self._confirm.set()
            self.emit({"type": "status", "text": msg.get("why") or "Stopped"})
            return
        if not self.running or self.agent is None:
            return
        self.agent.stop()  # first, so speak() refuses a caption that arrives before the hush
        self.hush()
        self._confirm_ok = False
        self._confirm.set()
        self.emit({"type": "status", "text": msg.get("why") or "Stopped"})

    def confirm_answer(self, msg: dict) -> None:
        self._confirm_ok = bool(msg.get("ok"))
        text = msg.get("text")
        self._confirm_text = text if isinstance(text, str) else None
        self._confirm.set()

    def voice_start(self, _msg: dict) -> None:
        """The mic button or the shortcut: listen, and take the next sentence as meant for JevDive."""
        self.hush()
        self.wake()
        self.listen()

    def wake(self) -> None:
        self.awake_until = time.monotonic() + AWAKE_SECONDS

    def listen(self) -> None:
        """Open the microphone for good: every sentence is heard until the user mutes it."""
        with self._listen_lock:  # the watchdog and a settings save can both ask at once
            self._listen()

    def _listen(self) -> None:
        self.muted = False
        if self._stt_running():  # the sidecar is the ear: the in-process recorder stays closed
            self.recording = False
            self.emit({"type": "recording", "on": True})
            return
        if self.recording:
            return
        if self.recorder is None or self.transcribe is None:
            self.emit({"type": "status", "text": 'Voice needs: pip install "jevdive[voice]"'})
            return
        self.early = None  # nothing heard before this start belongs to its first sentence
        self.recording = True
        self.emit({"type": "recording", "on": True})
        if hasattr(self.recorder, "microphone"):
            self.recorder.microphone = self.cfg.microphone
        try:
            self.recorder.start(on_level=lambda level: self.emit({"type": "level", "value": round(level, 3)}),
                                on_done=self._sentence_done, continuous=True, on_pause=self._paused)
        except Exception as e:  # no microphone, or it is in use: check_microphone tries again
            self.recording = False
            self.emit({"type": "recording", "on": False})
            if str(e) != self.mic_error:
                self.emit({"type": "error", "text": f"Could not open the microphone: {e}"})
            self.mic_error = str(e)
            return
        self.mic_error = None

    def check_microphone(self, now: float) -> None:
        """Keep always-on listening alive: reopen the microphone after it was unplugged, the PC slept, or it failed to open."""
        if self.muted or self.recorder is None or self.transcribe is None or self._stt_running():
            return
        if self.recording:
            if now - self.recorder.heard_at < MIC_STALL_SECONDS:
                return
            log.warning("no sound from the microphone for %.0f s; opening it again", now - self.recorder.heard_at)
            self._end_listening()
        self.recorder.refresh()  # find microphones plugged in since
        self.listen()

    def voice_stop(self, msg: dict) -> None:
        """Stop listening; transcribe and run the last words, unless the user cancelled."""
        with self._listen_lock:
            self._voice_stop(msg)

    def _voice_stop(self, msg: dict) -> None:
        self.hush()
        self.muted = True
        self.early = None
        if not self.recording:
            if self._stt_running():  # the sidecar stays up; the mic button only mutes what it hears
                self.emit({"type": "recording", "on": False})
            return
        self.recording = False
        wav = self.recorder.stop()
        self.emit({"type": "recording", "on": False})
        if msg.get("cancel"):
            return
        self.wake()  # the last words before the mic button are meant for JevDive
        threading.Thread(target=self._hear, args=(wav,), daemon=True).start()

    def _paused(self, wav: bytes, version: int) -> None:
        """The speaker paused: transcribe now, so the text is ready if that was the end of the sentence."""
        early: Future = Future()
        self.early = (version, early)
        try:
            early.set_result(self.transcribe(wav))
        except Exception as e:
            early.set_exception(e)

    def _sentence_done(self) -> None:
        """The speaker finished: act on that sentence while the microphone keeps listening for the next."""
        if not self.recording:
            return
        early, self.early = self.early, None
        current = early is not None and early[0] == self.recorder.version  # nothing said since that pause
        wav = self.recorder.take()
        threading.Thread(target=self._hear, args=(wav, True, early[1] if current else None), daemon=True).start()

    def _end_listening(self) -> None:
        with self._listen_lock:
            self.early = None  # a pause transcript from this session must not carry over a restart
            if self.recording:
                self.recording = False
                self.recorder.stop()
                self.emit({"type": "recording", "on": False})

    def _hear(self, wav: bytes, listening: bool = False, early: Future | None = None) -> None:
        try:
            text = early.result() if early is not None else self.transcribe(wav)
        except Exception as e:
            log.exception("transcription failed")
            self.emit({"type": "error", "text": f"Could not transcribe: {e}"})
            return
        if not text:  # silence, or noise
            if not listening:
                self.emit({"type": "status", "text": "I didn't catch that"})
            return
        log.info("heard: %s", private(text))
        if QUIT.match(text):
            self.quit()
            return
        if self.asking:  # a review is open: yes or no answers it, anything else waits for the next turn
            answer = YES.match(text) or NO.match(text)
            if answer is None:
                self.run_task({"text": text})
                return
            rest = text[answer.end():].strip(" ,.!?")
            if NO.match(text) and rest:  # "no, write to Alex": deny, and say what to do instead
                self.run_task({"text": rest})
            self.confirm_answer({"ok": bool(YES.match(text))})
            return
        if not self.running and self.cfg.wake_word and time.monotonic() > self.awake_until:
            match = WAKE.match(text)
            if match is None:  # not said to JevDive
                return
            text = match.group(1).strip()
            if not text or CHATTER.match(text):  # "Jev." alone, or just a hello: answer out loud
                self.wake()
                self.emit({"type": "summon", "label": ""})
                self.jev_reply(text)
                return
        self.awake_until = 0.0
        self.emit({"type": "transcript", "text": text})
        self.run_task({"text": text})  # a new task, or a change to the running one

    def quit(self) -> None:
        """The user said to close JevDive: stop work, close the microphone, and tell the app to quit."""
        self.stop({"why": "Closing"})
        self.hush()
        self.muted = True
        self._end_listening()
        self.emit({"type": "quit"})

    def new_chat(self, _msg: dict) -> None:
        self.chat_history = []
        if not self.running and self.agent is not None:
            self.agent.reset()
            self.prewarm()

    # -- called by the agent thread --------------------------------------------

    def ask(self, description: str) -> bool:
        """Blocks the agent until the user presses Allow or Deny."""
        self._confirm.clear()
        self._confirm_ok = False
        self.asking = True
        self._voice_gate_open = True
        self._voice_gate_heard = False
        self.emit({"type": "confirm", "text": description})
        try:
            self._confirm.wait(CONFIRM_TIMEOUT)
        finally:
            self.asking = False
            self._voice_gate_open = False
        return self._confirm_ok and not (self.agent and self.agent.stop_event.is_set())


# What the text chain is told when the user asks for a prompt: the shape of a prompt an agent can execute.
PROMPT_WRITER = (
    "You write prompts for AI coding agents. Rewrite the user's rough idea into the single best prompt "
    "they could paste into an agent box (Codex, Claude Code, Cursor, JevDive). Be specific and complete: "
    "the goal, the context, the constraints, the files, stack or tools when they matter, the steps in "
    "order, the acceptance criteria and how to verify the result. Keep every fact the user gave. Where a "
    "detail is missing, state a sensible assumption instead of asking a question. Reply with the prompt "
    "text only: no preamble, no commentary, no code fences."
)


# What the text chain is told when the user asked for the text itself (an image prompt, a story...).
TEXT_WRITER = (
    "You write exactly the text the user asked for, as the finished thing. If they ask for an "
    "image-generation prompt, write that prompt - subject, appearance, setting, lighting, colour "
    "palette, composition, lens or style - ready to paste into an image tool. If they ask for a "
    "story, message, caption, email, list or description, write that. Never write instructions for "
    "somebody else to do the job, never mention agents, tools, files or workspaces unless the user "
    "asked for them, and never tell anyone to create a file. Reply with the text only: no preamble, "
    "no commentary, no code fences."
)


def _decision_answer(result) -> str:
    """One sentence for the bar, from the loop's own outcome."""
    if result.outcome == "verified":
        return f"Done. {result.detail[:1].upper()}{result.detail[1:]}."
    if result.outcome == "abstained":
        return "I did not find anything to act on."
    if result.outcome == "denied":
        return "Okay, I did not do that."
    if result.outcome == "stopped":
        return "Stopped."
    if result.outcome == "error":
        return f"The decision model did not answer ({result.detail})."
    if result.outcome == "need_screen":
        return "I need to look at the screen for that, and I could not capture it."
    return f"Nothing changed after {result.steps} steps."


COMMANDS: dict[str, Callable[[Engine, dict], Any]] = {
    "hello": Engine.hello,
    "settings.get": Engine.get_settings,
    "settings.save": Engine.save_settings,
    "models.list": Engine.list_models,
    "microphones.list": Engine.list_microphones,
    "setup.status": Engine.setup_status,
    "setup.install": Engine.setup_install,
    "task.run": Engine.run_task,
    "decision.run": Engine.run_decision,
    "kev.select": Engine.kev_select,
    "kev.stop": Engine.kev_stop,
    "kev.status": Engine.kev_status,
    "kev.models": Engine.kev_models,
    "kev.download": Engine.kev_download,
    "magnitude.status": Engine.magnitude_status,
    "magnitude.explore": Engine.magnitude_explore,
    "magnitude.installed": Engine.magnitude_installed,
    "magnitude.plan": Engine.magnitude_plan,
    "magnitude.pull": Engine.magnitude_pull,
    "magnitude.stop": Engine.magnitude_stop,
    "magnitude.load": Engine.magnitude_load,
    "magnitude.recommend": Engine.magnitude_recommend,
    "magnitude.start": Engine.magnitude_start,
    "stt.status": Engine.stt_status,
    "stt.catalog": Engine.stt_catalog,
    "stt.download": Engine.stt_download,
    "stt.start": Engine.stt_start,
    "stt.stop": Engine.stt_stop,
    "stt.select": Engine.stt_select,
    "stt.hf_search": Engine.stt_hf_search,
    "stt.hf_files": Engine.stt_hf_files,
    "stt.hf_download": Engine.stt_hf_download,
    "speech.status": Engine.speech_status,
    "speech.install": Engine.speech_install,
    "speech.voices": Engine.speech_voices,
    "speech.use": Engine.speech_use,
    "call.start": Engine.call_start,
    "call.stop": Engine.call_stop,
    "call.status": Engine.call_status,
    "decision.status": Engine.decision_status,
    "llm.status": Engine.llm_status,
    "llm.chain.set": Engine.llm_chain_set,
    "llm.vision": Engine.llm_vision,
    "llm.compose": Engine.llm_compose,
    "decision.chain.set": Engine.decision_chain_set,
    "decision.test": Engine.decision_test,
    "key.set": Engine.key_set,
    "hf.search": Engine.hf_search,
    "hf.files": Engine.hf_files,
    "models.download": Engine.model_download,
    "models.downloads": Engine.downloads_list,
    "models.download.cancel": Engine.model_download_cancel,
    "task.stop": Engine.stop,
    "task.confirm": Engine.confirm_answer,
    "chat.new": Engine.new_chat,
    "voice.start": Engine.voice_start,
    "voice.stop": Engine.voice_stop,
    "voice.preview": Engine.preview_voice,
    "voice.hush": Engine.hush,
}


def _wire_voice(engine: Engine) -> None:
    """Microphone plus the best transcriber available: Parakeet on this PC, Whisper on this PC while
    Parakeet downloads, else the provider's API."""
    from jevdive import parakeet, voice

    if not voice.available():
        return
    if voice.local_available():
        whisper = voice.LocalWhisper()
        engine.transcribe = whisper.transcribe
        threading.Thread(target=_quietly, args=(whisper.warm,), daemon=True).start()
    else:
        from jevdive.llm import make_stt_client

        def cloud(wav: bytes) -> str:
            return voice.transcribe(make_stt_client(engine.cfg), engine.cfg.stt_api_model, wav)

        engine.transcribe = cloud
    if engine.cfg.speech_model == "parakeet" and parakeet.runtime_available():  # takes over once it is ready
        threading.Thread(target=_quietly, args=(lambda: _use_parakeet(engine),), daemon=True).start()
    engine.recorder = voice.Recorder(engine.cfg.microphone)
    if engine.speaker is not None:
        engine.recorder.deaf = lambda: engine.speaker.speaking


def _use_parakeet(engine: Engine) -> None:
    """Fetch Parakeet if it is missing, load it, and take over from Whisper for the next sentence."""
    from jevdive import parakeet

    if not parakeet.installed():
        log.info("fetching the Parakeet speech model (about 670 MB, once)")
        parakeet.install()
    model = parakeet.Parakeet()
    model.warm()
    engine.transcribe = model.transcribe
    log.info("speech to text: %s", model.name)


def _quietly(fn: Callable[[], Any]) -> None:
    try:
        fn()
    except Exception:  # the first task reports it properly
        log.warning("warm-up failed", exc_info=True)


class JsonOverlay:
    """The overlay as the agent sees it; every call becomes an event for the shell to draw."""

    def __init__(self, emit: Emit, on_say: Callable[[str], None] = lambda text: None) -> None:
        self.emit = emit
        self.on_say = on_say

    def _send(self, op: str, **args) -> None:
        self.emit({"type": "overlay", "op": op, "args": args})

    def point(self, x, y, label):
        self._send("point", x=x, y=y, label=label)

    def annotate(self, shape, geom, text, color):
        self._send("annotate", shape=shape, geom=geom, text=text, color=color)

    def say(self, text):
        self._send("say", text=text)
        self.on_say(text)

    def clear(self):
        self._send("clear")

    def pulse(self, x, y):
        self._send("pulse", x=x, y=y)

    def style(self, background, color):
        self._send("style", background=background, color=color)


def _stdout_emitter() -> Emit:
    lock = threading.Lock()
    out = sys.stdout

    def emit(event: dict) -> None:
        line = json.dumps(event, ensure_ascii=False)
        with lock:
            out.write(line + "\n")
            out.flush()

    return emit


def serve() -> int:
    """Run the engine on stdin/stdout until the shell closes stdin."""
    from jevdive import commands
    from jevdive import context as ctx
    from jevdive.actions import Executor
    from jevdive.agent import Agent
    from jevdive import elements, safety
    from jevdive.elements import make_reader
    from jevdive.llm import make_client
    from jevdive.logs import setup_logging
    from jevdive.monitor import InputMonitor
    from jevdive.screen import capture, enable_dpi_awareness
    from jevdive.speech import make_speaker
    from jevdive.tools import ToolBox

    setup_logging()
    enable_dpi_awareness()  # capture, input and overlay all agree on physical pixels
    sys.stdout.reconfigure(encoding="utf-8")
    emit = _stdout_emitter()
    cfg = load_config()
    executor = Executor(cfg.mouse_speed)
    toolbox = ToolBox(executor, capture=lambda: capture(cfg.screenshot_max_width, cfg.grid and not toolbox.relative),
                      overlay=JsonOverlay(emit, on_say=lambda text: engine.speak(text)), reader=make_reader())

    def make_agent(engine: Engine) -> Agent:
        _, model, _ = engine.cfg.resolve()
        executor.mouse_speed = engine.cfg.mouse_speed
        toolbox.relative = engine.cfg.relative_coordinates()
        previous = engine.agent

        def confirm(description: str) -> bool:
            with monitor.paused():
                handle = ctx.foreground_handle()
                ok = engine.ask(description)
                ctx.focus_handle(handle)  # after a Deny too: the agent's next keys must not land in the bar
            return ok

        agent = Agent(make_client(engine.cfg), model, toolbox, max_steps=engine.cfg.max_steps,
                      keep_screenshots=engine.cfg.keep_screenshots, settle_seconds=engine.cfg.settle_seconds,
                      confirm=confirm, confirm_all=engine.cfg.confirm_all_actions, on_event=engine.on_agent_event,
                      instructions=engine.cfg.instructions)
        if previous is not None:  # same conversation, current system prompt
            agent.messages = [agent.messages[0], *previous.messages[1:]]
        return agent

    engine = Engine(cfg, emit, make_agent)
    engine.overlay = toolbox.overlay  # every reply is drawn on the overlay, not printed in the bar
    engine.reader = toolbox.reader
    recall = commands.Recall()

    def quick(text: str) -> str | None:
        """Open an app, or run an everyday command, at once and without the model."""
        if engine.cfg.confirm_all_actions:
            return None
        parts = commands.sequence(text)  # "open notepad and type hello": every part must be one
        if parts:
            answers = [one(part) for part in parts]
            if any(answer is None for answer in answers):
                return None  # a part the table does not know: the whole sentence is a task
            return " ".join(answer for answer in answers if answer)
        return one(text)

    def one(text: str) -> str | None:
        from jevdive.apps import quick_open

        hit = quick_open(text)
        if hit is not None:
            name, program = hit
            emit({"type": "tool", "text": f"open({name})"})
            try:
                executor.open(program)
            except Exception as e:
                return f"Could not open {name}: {e}"
            return f"Opened {name}."
        command = recall.parse(text, time.monotonic())
        if command is None:
            return press_named(text)
        emit({"type": "tool", "text": command.done})
        if ctx.jevdive_in_front():  # the bar took the keyboard to show the last answer; these keys are for the app
            ctx.focus_handle(engine.context.get("handle"))
        try:
            commands.run(command, executor)
        except Exception as e:
            return f"Could not do that: {e}"
        return command.done

    def press_named(text: str) -> str | None:
        """"Click Save", "open the File menu": press the one control on screen with that name, without the model."""
        if toolbox.reader is None or elements.SAID.match(text.strip()) is None:
            return None
        screen, handle = elements.primary_screen(), engine.context.get("handle")
        try:  # the app in front; when that is JevDive's own bar, the app it was summoned over
            listed = toolbox.reader.read(screen) or (toolbox.reader.read(screen, handle) if handle else [])
            el = elements.match(text, listed)
        except Exception:
            log.warning("could not read the controls on screen", exc_info=True)
            return None
        if el is None or safety.risky_control(elements.describe(el)):  # the model decides, and asks first
            return None
        emit({"type": "tool", "text": f"press {elements.describe(el)}"})
        x, y = el.center
        toolbox.overlay.pulse(x, y)
        try:
            if toolbox.reader.press(el) is None:
                executor.click(x, y)
        except Exception as e:
            return f"Could not press {el.name}: {e}"
        return f"Pressed {el.name}."

    def quick_action(action) -> str:
        emit({"type": "tool", "text": action.done})
        try:
            commands.run(commands.Command(action.done, list(action.steps)), executor)
        except Exception as error:
            return f"Could not do that: {error}"
        return action.done

    engine.quick_action = quick_action
    engine.quick = quick
    engine.speaker = make_speaker(cfg)
    _wire_voice(engine)

    def on_hotkey() -> None:
        if engine.running or engine.decision_running:
            engine.stop({"why": "Stopped"})
            return
        context = {"window": ctx.active_window_title(), "handle": ctx.foreground_handle()}
        if engine.cfg.grab_selection:
            context["selection"] = ctx.grab_selection()
        engine.context = context
        label = [f"In: {context['window'][:60]}"] if context.get("window") else []
        if context.get("selection"):
            label.append(f"Selection: {len(context['selection'])} chars")
        emit({"type": "summon", "label": "  ".join(label)})
        engine.voice_start({})  # the shortcut wakes JevDive: the next sentence needs no "Jev"

    def on_takeover(seconds: float) -> None:
        if engine.running and engine.agent is not None:
            engine.agent.hold(seconds)

    def on_call() -> None:
        if engine.call_active:
            engine.call_stop({})
        else:
            engine.call_start({})

    monitor = InputMonitor(cfg.hotkey, executor, on_hotkey=on_hotkey, on_stop=lambda why: engine.stop({"why": why}),
                           on_takeover=on_takeover, mouse_interrupt=cfg.mouse_interrupt, stop_key=cfg.stop_key,
                           call_key=cfg.call_key, on_call=on_call)

    # Focus goes back to the user's app before the agent acts; the stop key and mouse watch it.
    original_work = engine._work

    def work(text: str, context: dict) -> None:
        ctx.focus_handle(engine.context.get("handle"))
        monitor.arm()
        try:
            original_work(text, context)
        finally:
            monitor.disarm()

    engine._work = work  # type: ignore[method-assign]

    def on_saved(saved: Config) -> None:
        monitor.stop_key = saved.stop_key  # read on every key press, so no restart needed
        monitor.call_key = saved.call_key
        if saved.hotkey != monitor.hotkey:
            monitor.stop()
            monitor.hotkey = saved.hotkey
            monitor.start()

    engine.on_saved = on_saved
    monitor.start()
    emit({"type": "ready", **engine.hello({})})
    emit({"type": "theme", "theme": cfg.theme})
    sidecar = engine.stt_autostart()  # the jevdive-stt sidecar starts with the app and is never stopped
    if not sidecar.get("running"):
        engine.listen()  # no sidecar yet: the in-process recorder listens instead

    def watch_microphone() -> None:
        while True:
            time.sleep(2)
            engine.check_microphone(time.monotonic())

    threading.Thread(target=watch_microphone, daemon=True).start()
    engine.prewarm()
    for line in sys.stdin:
        if line.strip():
            engine.handle_line(line)
    monitor.stop()
    return 0
