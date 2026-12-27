"""User configuration, stored as JSON in ~/.jevdive/config.json."""

from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass, fields
from pathlib import Path

from .magnitude import BASE_URL


def config_dir() -> Path:
    return Path(os.environ.get("JEVDIVE_HOME") or Path.home() / ".jevdive")


def config_file() -> Path:
    return config_dir() / "config.json"


# provider -> (base_url, default model, env var holding the API key)
# Every one of these speaks the OpenAI-compatible Chat Completions API, so any
# model with vision and tool calling works. Providers not listed here still work
# as custom providers: `jevdive init --provider <name> --base-url <url> --model <id>`.
PRESETS: dict[str, tuple[str, str, str | None]] = {
    "openai": ("https://api.openai.com/v1", "gpt-4.1", "OPENAI_API_KEY"),
    "anthropic": ("https://api.anthropic.com/v1/", "claude-sonnet-5-5", "ANTHROPIC_API_KEY"),
    "gemini": (
        "https://generativelanguage.googleapis.com/v1beta/openai/",
        "gemini-2.5-flash",
        "GEMINI_API_KEY",
    ),
    "xai": ("https://api.x.ai/v1", "grok-4", "XAI_API_KEY"),
    "groq": ("https://api.groq.com/openai/v1", "meta-llama/llama-4-scout-17b-16e-instruct", "GROQ_API_KEY"),
    "mistral": ("https://api.mistral.ai/v1", "mistral-medium-latest", "MISTRAL_API_KEY"),
    "together": ("https://api.together.xyz/v1", "Qwen/Qwen2.5-VL-72B-Instruct", "TOGETHER_API_KEY"),
    "openrouter": ("https://openrouter.ai/api/v1", "openai/gpt-4.1", "OPENROUTER_API_KEY"),
    "magnitude": (BASE_URL, "", None),  # JevDive's own engine; model = the loaded one
    "ollama": ("http://localhost:11434/v1", "qwen3-vl:8b-instruct", None),
    "lmstudio": ("http://localhost:1234/v1", "local-model", None),
    "fireworks": ("https://api.fireworks.ai/inference/v1", "accounts/fireworks/models/llama4-maverick-instruct-basic", "FIREWORKS_API_KEY"),
    "deepinfra": ("https://api.deepinfra.com/v1/openai", "meta-llama/Llama-4-Maverick-17B-128E-Instruct-FP8", "DEEPINFRA_API_KEY"),
    "github": ("https://models.github.ai/inference", "openai/gpt-4.1", "GITHUB_TOKEN"),
    "nvidia": ("https://integrate.api.nvidia.com/v1", "nvidia/nemotron-3.5-super-vl-120b-a12b", "NVIDIA_API_KEY"),
}

# Printed (and shown in Settings) as the quickest way in: a free key, no card.
FREE_TIER_HINT = {
    "gemini": "free tier at aistudio.google.com/apikey",
    "nvidia": "free credits at build.nvidia.com",
    "github": "free with a GitHub account at models.github.ai",
}


# Providers whose PRESET default model reads images: the LLM tab is System 2 (the vision planner),
# so a text-only model there is a bug, not a choice. Magnitude, ollama and lmstudio are absent on
# purpose - their vision depends on which model the user loaded, so it is decided per model.
VISION_PRESETS: frozenset[str] = frozenset(
    {"openai", "anthropic", "gemini", "xai", "groq", "together", "openrouter", "fireworks", "deepinfra", "github", "nvidia"}
)
# Models that give positions from 0 to 1000 across the screenshot, whatever they are told.
RELATIVE_MODELS = re.compile(r"qwen-?3-?vl", re.I)


@dataclass
class Config:
    provider: str = "openai"
    base_url: str | None = None
    model: str | None = None
    api_key: str | None = None

    # The closed-candidate decision loop (cua-driver). "mock" picks the first offered
    # action; "kev" is a local Kev llama-server (/v1/systemone); "openjev" is any
    # System One endpoint. The default chain is Jev (TypeSafe) alone: a failure is reported
    # as it happened, never handed silently to another provider. Fallbacks are opt-in, set in
    # the Decision Model tab's chain editor.
    decision_provider: str = "typesafe"
    decision_fallback: str = ""  # comma-separated providers tried, in order, when the primary fails
    decision_base_url: str = ""  # e.g. http://127.0.0.1:8010 for a local Kev llama-server
    decision_model: str = "kev"
    llm_chain: str = ""  # comma-separated LLM providers tried in order when composing text (empty: the active one)
    llm_vision: bool = False  # a custom / hub-endpoint provider only reads images when the user says it does
    # Jev with images (experimental): the screenshot rides along in the decision request so the
    # decision model can see the screen. Turns the LLM back into the conversational writer only.
    decision_images: bool = False
    # Modelless Actions: the everyday commands (scroll, new tab, copy, open chrome, 12 x 7...)
    # run on the spot with no model call; anything they do not match goes to the chain as usual.
    modelless_actions: bool = True
    # Annotate Answers: every finished reply is shown on screen - a caption, a pointer, a box, a circle
    # or an arrow around the control it is about - chosen per reply by the decision model, instead of
    # being printed in JevDive's bar. Off: replies are printed in the bar as before.
    annotate_answers: bool = True
    call_key: str = "<ctrl>+<shift>+<space>"  # starts and ends a call (an open session)
    voice_allow_words: str = ""  # extra words that approve a pending Allow prompt (comma-separated)
    voice_deny_words: str = ""  # extra words that refuse a pending Allow prompt (comma-separated)
    gate_threshold: float = 0.6  # below this the context gate verdict is unclear ("Did you mean me?")
    stt_model: str = ""  # the speech-to-text model the jevdive-stt sidecar runs
    stt_models_dir: str = ""  # where the speech models live; empty means <data>/models/stt
    kev_model: str = ""  # the local decision model to run (kev-4b, kev-9b, kev-27b, kev-0.8b, cua-s1)
    kev_models_dir: str = ""  # where the Kev GGUFs live; empty means <data>/models/kev
    kev_python: str = ""  # interpreter with `kev` installed, for Kev-0.8B (kev.serve); empty = this app's python
    kev_port: int = 0  # the port the managed local decision server last answered on (0 = none running)
    decision_min_score: float = 0.55
    decision_min_margin: float = 0.15
    decision_max_steps: int = 12

    hotkey: str = "<ctrl>+<shift>+<space>"  # the call toggle: press it to summon, press it again to stop
    stop_key: str = "esc"  # pressed twice in quick succession while a task runs
    theme: str = "paper"  # "paper", "night", or "system" (follow Windows)
    max_steps: int = 30
    screenshot_max_width: int = 1280
    grid: bool = True
    coordinates: str = "auto"  # how the model gives positions: "pixels", "relative" (0 to 1000), or by its name
    settle_seconds: float = 1.5  # most time to wait for the screen to settle after acting
    keep_screenshots: int = 2

    mouse_speed: float = 0.15  # seconds per cursor move; 0 = instant
    confirm_all_actions: bool = False
    mouse_interrupt: bool = True
    grab_selection: bool = True
    wake_word: bool = False  # True: with no task running, act only on sentences that start with "Jev"
    microphone: str = ""  # input device name; empty means the system default microphone
    instructions: str = ""  # the user's own rules, added to every task
    speak_captions: bool = False  # off by default: say on-screen captions out loud, when the speak extra is installed
    speaker_voice: str = "af_heart"  # a Kokoro voice; Settings lists them

    stt_api_model: str = "whisper-1"  # the provider's API transcription model (when no local model runs)
    speech_model: str = "parakeet"  # on this PC: "parakeet", or "whisper" for Whisper base.en only
    stt_base_url: str | None = None
    stt_api_key: str | None = None

    def resolve(self) -> tuple[str, str, str]:
        """Return (base_url, model, api_key) after applying presets and env vars.

        Providers in PRESETS use their preset endpoint and default model. Anything
        else (a custom provider, e.g. a private OpenAI-compatible endpoint) takes
        its base URL and model from the config file, both of which are required.
        """
        from jevdive.bridges import BACKENDS

        if self.provider in BACKENDS:  # the vendor's CLI signs in; no key, its own default model
            return "", self.model or "", "subscription"
        preset = PRESETS.get(self.provider)
        if preset is None:
            base = self.base_url or ""
            model = self.model or ""
            if not base:
                raise ValueError(
                    f"Set `base_url` for custom provider {self.provider!r}: "
                    f"jevdive init --provider {self.provider!r} --base-url <url>"
                )
            if not model:
                raise ValueError(
                    f"Set `model` for custom provider {self.provider!r}: "
                    f"jevdive init --provider {self.provider!r} --model <id>"
                )
            key = (
                self.api_key
                or os.environ.get("JEVDIVE_API_KEY")
                or _keychain(self.provider)
                or "not-needed"
            )
            return base, model, key
        base, model, env = preset
        key = (
            self.api_key
            or os.environ.get("JEVDIVE_API_KEY")
            or (os.environ.get(env) if env else None)
            or _keychain(self.provider)
            or "not-needed"
        )
        model = self.model or model
        if not model and self.provider == "magnitude":
            # the service knows which model it has loaded; ask it
            from jevdive.magnitude import default_model

            model = default_model() or ""
        if not model:
            raise ValueError(f"Set `model` for provider {self.provider!r}: jevdive init --model <id>")
        return self.base_url or base, model, key

    def relative_coordinates(self) -> bool:
        if self.coordinates in ("pixels", "relative"):
            return self.coordinates == "relative"
        return RELATIVE_MODELS.search(self.resolve()[1]) is not None

    def resolve_stt(self) -> tuple[str, str]:
        base, _, key = self.resolve()
        return self.stt_base_url or base, self.stt_api_key or _keychain("stt") or key


def _keychain(name: str) -> str | None:
    from jevdive.secrets import get_key

    return get_key(name)


_ENV_OVERRIDES = {
    "JEVDIVE_PROVIDER": "provider",
    "JEVDIVE_MODEL": "model",
    "JEVDIVE_BASE_URL": "base_url",
}


def load_config(path: Path | None = None) -> Config:
    path = path or config_file()
    data: dict = {}
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
    known = {f.name for f in fields(Config)}
    cfg = Config(**{k: v for k, v in data.items() if k in known})
    from jevdive.speech import KOKORO_VOICES

    if cfg.speaker_voice not in KOKORO_VOICES:  # a voice from an older engine, or a hand-edited config
        cfg.speaker_voice = Config.speaker_voice
    if cfg.stt_model:
        from jevdive import stt_catalog

        if cfg.stt_model not in {row["id"] for row in stt_catalog.rows()}:
            cfg.stt_model = ""  # a cloud model name from an older config; the sidecar needs a catalog id
    for env, attr in _ENV_OVERRIDES.items():
        if os.environ.get(env):
            setattr(cfg, attr, os.environ[env])
    return cfg


def save_config(cfg: Config, path: Path | None = None) -> Path:
    path = path or config_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    # Secrets never get written by us; keep keys in environment variables.
    data = {k: v for k, v in asdict(cfg).items() if k not in ("api_key", "stt_api_key")}
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return path
