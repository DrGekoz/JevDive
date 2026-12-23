"""Spoken captions: text to speech on this PC, with Kokoro.

Kokoro (Apache-2.0) runs through onnxruntime, installed with the speak extra:
pip install "jevdive[speak]". It needs no PyTorch. Its models (about 350 MB) download on
first use into <config dir>/models/kokoro, and a caption is handed to the loudspeaker a
quarter of a second at a time, so Stop is heard quickly.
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
ECHO_SECONDS = 0.4  # the room still carries the voice for this long after it ends

_CODE = re.compile(r"```.*?(?:```|$)", re.S)
_LINK = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_URL = re.compile(r"https?://\S+")
_MARKS = re.compile(r"^\s*(?:[-*+]|#+|>)\s+", re.M)
_EMPHASIS = re.compile(r"\*\*|__|`")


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


def _open_output(rate: int):
    import sounddevice as sd

    return sd.OutputStream(samplerate=rate, channels=1, dtype="float32")


class Speaker:
    """Says captions out loud, one at a time and in the background. Each one is said to the end; of those that
    come meanwhile, only the newest is said next, so the voice keeps up with the screen."""

    def __init__(self, voice: str = "af_heart", load: Callable[[], Any] | None = None,
                 open_output: Callable[[int], Any] = _open_output, echo_seconds: float = ECHO_SECONDS) -> None:
        self.voice = voice
        self._load = load or KokoroVoice  # looked up when first needed: KokoroVoice is defined below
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

    def restart(self, voice: str, on_state: Callable[[str], None] = lambda state: None) -> None:
        """Swap to another voice now: hush, drop the loaded model, load the new voice off the thread.
        on_state hears "restarting", then "active" or "error"."""
        self.hush()
        self.voice = voice
        threading.Thread(target=self._reload, args=(voice, on_state), daemon=True).start()

    def _reload(self, voice: str, on_state: Callable[[str], None]) -> None:
        on_state("restarting")
        try:
            with self._lock:
                self._model = None  # the old model goes before the new one loads
            with self._lock:
                self._ready().prepare(voice)  # loads Kokoro again, which also reads the voice pack
            on_state("active")
        except Exception:
            log.warning("the voice did not restart", exc_info=True)
            on_state("error")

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


# -- Kokoro: the speaking engine, on onnxruntime ----------------------------------------

# Kokoro v1.0 voices (American and British English).
KOKORO_VOICES = ("af_heart", "af_alloy", "af_aoede", "af_bella", "af_jessica", "af_kore", "af_nicole", "af_nova",
                 "af_river", "af_sarah", "af_sky", "am_adam", "am_echo", "am_eric", "am_fenrir", "am_liam",
                 "am_michael", "am_onyx", "am_puck", "am_santa", "bf_alice", "bf_emma", "bf_isabella", "bf_lily",
                 "bm_daniel", "bm_fable", "bm_george", "bm_lewis")
KOKORO_RELEASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
KOKORO_FILES = ("kokoro-v1.0.onnx", "voices-v1.0.bin")
KOKORO_FILE_BYTES = {"kokoro-v1.0.onnx": 326_604_196, "voices-v1.0.bin": 27_646_248}

# What Settings says it is installing: one small model, on the CPU, for everybody. A bigger Kokoro
# does not exist on this release, and 350 MB is small enough that no GPU is worth the extra pain.
SPEECH_MODEL = "Kokoro v1.0 (small)"
SPEECH_MODEL_NOTE = "≈350 MB · CPU (onnxruntime) · 24 kHz · 28 English voices in the pack"
SPEECH_SAMPLE_RATE = 24000

# A voice id's first letter is its language, the second its gender (af_heart: American English, female).
VOICE_LANGUAGES = {
    "a": "en-US",
    "b": "en-GB",
    "e": "es",
    "f": "fr-FR",
    "h": "hi",
    "i": "it",
    "j": "ja",
    "p": "pt-BR",
    "z": "cmn",
}


def model_dir() -> Path:
    """Where Kokoro's two files live (and where Settings reports them from)."""
    return _kokoro_dir()


_pack_cache: tuple[str, tuple[str, ...]] | None = None  # (the pack's size:mtime, the voices read from it)


def _file_state() -> list[tuple[str, Path, int]]:
    folder = _kokoro_dir()
    out: list[tuple[str, Path, int]] = []
    for name in KOKORO_FILES:
        path = folder / name
        size = path.stat().st_size if path.is_file() else 0
        out.append((name, path, size))
    return out


def downloaded() -> bool:
    """True when both Kokoro files are on disk, whole."""
    return all(size >= KOKORO_FILE_BYTES.get(name, 1) * 0.9 for name, _path, size in _file_state())


def disk_bytes() -> int:
    """How much of Kokoro is already on disk, in bytes."""
    return sum(size for _name, _path, size in _file_state())


def total_bytes() -> int:
    return sum(KOKORO_FILE_BYTES.get(name, 0) for name in KOKORO_FILES)


def hardware_note() -> str:
    """One line about where it runs: the CPU, whichever CPU this is."""
    import os
    import platform

    cores = os.cpu_count() or 0
    chip = platform.processor() or platform.machine() or "CPU"
    return f"{chip} · {cores} cores · CPU only" if cores else chip


def voice_pack() -> tuple[str, ...]:
    """The voices in the downloaded pack (54 across the languages Kokoro v1.0 ships), else the v1.0 English list."""
    global _pack_cache
    path = _kokoro_dir() / KOKORO_FILES[1]
    stamp = f"{path.stat().st_size}:{path.stat().st_mtime_ns}" if path.is_file() else ""
    if _pack_cache and _pack_cache[0] == stamp:
        return _pack_cache[1]
    voices = KOKORO_VOICES
    if path.is_file() and path.stat().st_size:
        try:
            import numpy

            with numpy.load(str(path)) as pack:  # an .npz holding one array per voice name
                voices = tuple(sorted(str(name) for name in pack.files))
        except Exception:
            log.warning("could not read the Kokoro voice pack", exc_info=True)
    _pack_cache = (stamp, voices)
    return voices


def voice_rows() -> list[dict[str, Any]]:
    """Every voice as a row for Settings: id, a readable name, its language, its gender."""
    rows: list[dict[str, Any]] = []
    for voice in voice_pack():
        language = VOICE_LANGUAGES.get(voice[:1], "")
        gender = "female" if voice[1:2] == "f" else "male" if voice[1:2] == "m" else ""
        name = voice[3:] if len(voice) > 3 else voice
        rows.append({"id": voice, "name": name[:1].upper() + name[1:], "language": language, "gender": gender, "english": voice[:1] in ("a", "b")})
    rows.sort(key=lambda row: (not row["english"], row["language"], row["name"]))
    return rows


def voices_for() -> tuple[str, ...]:
    """The voices Kokoro knows: the installed pack when there is one, else the v1.0 English list."""
    return voice_pack()


def kokoro_available() -> bool:
    """True when the speak extra is installed. Looks without importing: onnxruntime takes a moment to load."""
    try:
        import sounddevice  # noqa: F401
    except Exception:
        return False
    return importlib.util.find_spec("kokoro_onnx") is not None


def _kokoro_dir() -> Path:
    from jevdive.config import config_dir

    folder = config_dir() / "models" / "kokoro"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _fetch(url: str, path: Path, on_block=None, keep_going=lambda: True) -> None:
    """Download one model file to <name>.part, then move it into place. on_block(bytes) hears the progress."""
    import urllib.request

    part = path.with_suffix(path.suffix + ".part")
    log.info("downloading %s", url)
    with urllib.request.urlopen(url, timeout=120) as response, open(part, "wb") as handle:
        while keep_going():
            block = response.read(1 << 20)
            if not block:
                break
            handle.write(block)
            if on_block is not None:
                on_block(len(block))
    part.replace(path)


def install(on_progress=None, keep_going=lambda: True) -> None:
    """Download whatever Kokoro still needs, whole. on_progress(name, done_bytes, size_bytes)."""
    for name in KOKORO_FILES:
        target = _kokoro_dir() / name
        size = KOKORO_FILE_BYTES.get(name, 0)
        have = target.stat().st_size if target.is_file() else 0
        if have >= size * 0.9:
            if on_progress is not None:
                on_progress(name, size, size)
            continue
        done = [0]

        def block(length: int) -> None:
            done[0] += length
            if on_progress is not None:
                on_progress(name, done[0], size)

        if not keep_going():
            raise RuntimeError("install cancelled")
        _fetch(KOKORO_RELEASE + name, target, block, keep_going)


class KokoroVoice:
    """Kokoro through kokoro-onnx, on the CPU. One sentence at a time, a quarter second handed over at a time."""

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
        self.rate = SPEECH_SAMPLE_RATE

    def prepare(self, name: str) -> str:
        """Kokoro's voices are all loaded with the model; an unknown name falls back to af_heart."""
        return name if name in voice_pack() else "af_heart"

    def _language(self, name: str) -> str:
        """The voice's own language: kokoro-onnx wants en-us, en-gb, es, fr-fr, cmn..."""
        return VOICE_LANGUAGES.get(name[:1], "en-us")

    def stream(self, text: str, stop: threading.Event, name: str):
        """Kokoro synthesises a caption whole; it is handed over a quarter second at a time so a stop is heard."""
        voice = self.prepare(name)
        samples, rate = self._model.create(text, voice=voice, speed=1.0, lang=self._language(voice))
        self.rate = rate
        step = max(1, int(rate * 0.25))
        for start in range(0, len(samples), step):
            if stop.is_set():
                return
            yield samples[start:start + step]


def make_speaker(cfg) -> Speaker | None:
    """A speaker when Kokoro is installed; its voice loads in the background."""
    if not kokoro_available():
        return None
    speaker = Speaker(cfg.speaker_voice)
    if cfg.speak_captions:
        threading.Thread(target=speaker.warm, daemon=True).start()
    return speaker
