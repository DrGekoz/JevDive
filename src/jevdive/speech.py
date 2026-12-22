"""Spoken captions: text to speech on this PC, with Pocket TTS or Kokoro.

Pocket TTS (Kyutai, MIT) runs on the CPU and streams, so the first sound comes about 0.1 s
after the caption, measured on a desktop CPU. It needs PyTorch, hence an optional extra:
pip install "jevdive[speak]". The first use downloads about 220 MB.

Kokoro (Apache-2.0) runs through onnxruntime (pip install kokoro-onnx) and needs no PyTorch;
its models (about 310 MB) download on first use into <config dir>/models/kokoro.
"""

from __future__ import annotations

import importlib.util
import logging
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable

from jevdive.voice import PLAYING

log = logging.getLogger(__name__)

MAX_SPOKEN = 600  # characters; a longer caption is on screen anyway
SAMPLE = "Hi, I'm JevDive. This is how I sound."
# The English voices that come with Pocket TTS, without those licensed for non-commercial use only.
VOICES = ("alba", "anna", "azelma", "bill_boerst", "caro_davy", "charles", "eponine", "eve", "fantine", "george", "jane",
          "javert", "marius", "mary", "michael", "paul", "peter_yearsley", "stuart_bell", "vera")
ECHO_SECONDS = 0.4  # the room still carries the voice for this long after it ends

_CODE = re.compile(r"```.*?(?:```|$)", re.S)
_LINK = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_URL = re.compile(r"https?://\S+")
_MARKS = re.compile(r"^\s*(?:[-*+]|#+|>)\s+", re.M)
_EMPHASIS = re.compile(r"\*\*|__|`")


def available() -> bool:
    """True when the speak extra is installed. Looks without importing: PyTorch takes seconds to load."""
    try:
        import sounddevice  # noqa: F401
    except Exception:
        return False
    return importlib.util.find_spec("pocket_tts") is not None


def spoken(text: str) -> str:
    """The part of a caption worth saying: no code, markup or addresses, and not for minutes."""
    text = _LINK.sub(r"\1", _CODE.sub("", text))
    text = _EMPHASIS.sub("", _MARKS.sub("", _URL.sub("a link", text)))
    text = re.sub(r"\n\s*\n", "\n", text).strip()
    letters = [c for c in text if c.isalpha()]
    if not letters or sum(c.isascii() for c in letters) < 0.8 * len(letters):  # the voice speaks English; it can't read other scripts
        return ""
    if len(text) > MAX_SPOKEN:
        cut = text[:MAX_SPOKEN]
        end = max(cut.rfind(mark) for mark in (". ", "! ", "? ", "\n"))
        text = cut[: end + 1].strip() if end > 0 else cut.rsplit(" ", 1)[0]
    return text


def closing_caption(answer: str, captions: list[str]) -> str:
    """The task's answer as its last caption, or "" when it adds nothing to the captions already shown."""
    text = spoken(answer)
    if captions and (text.rstrip(".!").lower() == "done" or text == spoken(captions[-1])):
        return ""
    return text


class PocketVoice:
    """Pocket TTS, loaded, with the voices used so far. Not safe to use from two threads at once."""

    def __init__(self) -> None:
        from pocket_tts import TTSModel

        self._model = TTSModel.load_model()
        self._voices: dict[str, Any] = {}
        self.rate = self._model.sample_rate

    def prepare(self, name: str) -> Any:
        """Get a voice ready; the first time, it is a small download."""
        if name not in self._voices:
            self._voices[name] = self._model.get_state_for_audio_prompt(name)
        return self._voices[name]

    def stream(self, text: str, stop: threading.Event, name: str):
        for chunk in self._model.generate_audio_stream(self.prepare(name), text, stop=stop):
            yield chunk.numpy()


def _open_output(rate: int):
    import sounddevice as sd

    return sd.OutputStream(samplerate=rate, channels=1, dtype="float32")


class Speaker:
    """Says captions out loud, one at a time and in the background. Each one is said to the end; of those that
    come meanwhile, only the newest is said next, so the voice keeps up with the screen."""

    def __init__(self, voice: str = "alba", load: Callable[[], Any] = PocketVoice,
                 open_output: Callable[[int], Any] = _open_output, echo_seconds: float = ECHO_SECONDS) -> None:
        self.voice = voice
        self._load = load
        self._open_output = open_output
        self._echo_seconds = echo_seconds
        self._model: Any = None
        self._lock = threading.Lock()  # one caption uses the voice at a time
        self._stop = threading.Event()
        self._newest = 0
        self._audible = False
        self._quiet_at = 0.0

    @property
    def speaking(self) -> bool:
        """True while the voice can be heard, and a moment longer: a microphone hears the room too."""
        return self._audible or time.monotonic() < self._quiet_at

    def warm(self) -> None:
        """Load the voice ahead of the first caption."""
        try:
            with self._lock:
                self._ready().prepare(self.voice)
        except Exception:
            log.warning("the voice did not load", exc_info=True)

    def say(self, text: str) -> None:
        text = spoken(text)
        if not text:
            return
        self._start(text, self.voice)

    def preview(self, voice: str, on_state: Callable[[str], None] = lambda state: None) -> None:
        """Let the user hear a voice now. on_state gets "loading", "speaking" and "done", from another thread."""
        self.hush()
        self._start(SAMPLE, voice, on_state)

    def _start(self, text: str, voice: str, on_state: Callable[[str], None] = lambda state: None) -> None:
        self._newest += 1
        args = (text, voice, self._stop, self._newest, on_state)
        threading.Thread(target=self._say, args=args, daemon=True).start()

    def hush(self) -> None:
        """Stop talking now, and drop what was waiting to be said."""
        self._stop.set()
        self._stop = threading.Event()

    def _ready(self) -> Any:
        if self._model is None:
            self._model = self._load()
        return self._model

    def _say(self, text: str, voice: str, stop: threading.Event, number: int, on_state: Callable[[str], None]) -> None:
        on_state("loading")
        try:
            with self._lock:
                model = self._ready()
                model.prepare(voice)
                if not stop.is_set() and number == self._newest:
                    on_state("speaking")
                    with PLAYING:
                        self._play(model, text, voice, stop)
        except Exception:  # no loudspeaker, or no voice: the caption is on screen
            log.warning("could not say the caption", exc_info=True)
        finally:
            on_state("done")

    def _play(self, model: Any, text: str, voice: str, stop: threading.Event) -> None:
        output = self._open_output(model.rate)
        try:
            output.start()
            for chunk in model.stream(text, stop, voice):
                if stop.is_set():
                    break
                self._audible = True
                output.write(chunk)
            if stop.is_set():
                output.abort()
            else:
                output.stop()  # waits for the last sound to play
        finally:
            output.close()
            self._quiet_at = time.monotonic() + self._echo_seconds
            self._audible = False


# -- Kokoro: the second speaking engine, on onnxruntime --------------------------------

ENGINES = ("pocket", "kokoro")
# Kokoro v1.0 voices (American and British English).
KOKORO_VOICES = ("af_heart", "af_alloy", "af_aoede", "af_bella", "af_jessica", "af_kore", "af_nicole", "af_nova",
                 "af_river", "af_sarah", "af_sky", "am_adam", "am_echo", "am_eric", "am_fenrir", "am_liam",
                 "am_michael", "am_onyx", "am_puck", "am_santa", "bf_alice", "bf_emma", "bf_isabella", "bf_lily",
                 "bm_daniel", "bm_fable", "bm_george", "bm_lewis")
KOKORO_RELEASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
KOKORO_FILES = ("kokoro-v1.0.onnx", "voices-v1.0.bin")


def voices_for(engine: str) -> tuple[str, ...]:
    """The voices the engine knows."""
    return KOKORO_VOICES if engine == "kokoro" else VOICES


def kokoro_available() -> bool:
    return importlib.util.find_spec("kokoro_onnx") is not None


def available_for(engine: str) -> bool:
    """True when the chosen engine is installed."""
    return kokoro_available() if engine == "kokoro" else available()


def _kokoro_dir() -> Path:
    from jevdive.config import config_dir

    folder = config_dir() / "models" / "kokoro"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _fetch(url: str, path: Path) -> None:
    """Download one model file to <name>.part, then move it into place."""
    import urllib.request

    part = path.with_suffix(path.suffix + ".part")
    log.info("downloading %s", url)
    with urllib.request.urlopen(url, timeout=120) as response, open(part, "wb") as handle:
        while True:
            block = response.read(1 << 20)
            if not block:
                break
            handle.write(block)
    part.replace(path)


class KokoroVoice:
    """Kokoro through kokoro-onnx, on the CPU. The models download on first use."""

    def __init__(self) -> None:
        from kokoro_onnx import Kokoro

        folder = _kokoro_dir()
        paths: list[str] = []
        for name in KOKORO_FILES:
            path = folder / name
            if not path.exists() or path.stat().st_size == 0:
                _fetch(KOKORO_RELEASE + name, path)
            paths.append(str(path))
        self._model = Kokoro(paths[0], paths[1])
        self.rate = 24000

    def prepare(self, name: str) -> str:
        """Kokoro's voices are all loaded with the model; an unknown name falls back to af_heart."""
        return name if name in KOKORO_VOICES else "af_heart"

    def stream(self, text: str, stop: threading.Event, name: str):
        """Kokoro synthesises a caption whole; it is handed over a quarter second at a time so a stop is heard."""
        samples, rate = self._model.create(text, voice=self.prepare(name), speed=1.0, lang="en-us")
        self.rate = rate
        step = max(1, int(rate * 0.25))
        for start in range(0, len(samples), step):
            if stop.is_set():
                return
            yield samples[start:start + step]


def make_speaker(cfg) -> Speaker | None:
    """A speaker when the chosen engine is installed; its voice loads in the background."""
    engine = getattr(cfg, "tts_engine", "pocket")
    if not available_for(engine):
        return None
    speaker = Speaker(cfg.speaker_voice, load=KokoroVoice if engine == "kokoro" else PocketVoice)
    if cfg.speak_captions:
        threading.Thread(target=speaker.warm, daemon=True).start()
    return speaker
