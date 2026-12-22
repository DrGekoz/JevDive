"""Voice input: record from the microphone, stop when the speaker goes quiet, transcribe.

Transcription runs on this PC with Parakeet (parakeet.py), or with Whisper (faster-whisper,
base.en) until Parakeet is fetched: about 0.55 s for a short command on a laptop CPU, measured. It starts while the speaker is
still pausing, so most of that time is gone by the moment the sentence ends. Without it, a speech-to-text API.
Needs the optional extra: pip install "jevdive[voice]".
"""

from __future__ import annotations

import io
import logging
import os
import threading
import time
import wave
from typing import Callable

SAMPLE_RATE = 16000
SPEECH_LEVEL = 0.02  # RMS of a chunk, 0..1: never call anything quieter speech
QUIET_LEVEL = 0.012
SPEECH_OVER_NOISE = 2.5  # speech is this many times louder than the room
QUIET_OVER_NOISE = 1.6  # and quiet is anything this close to the room's own noise
QUIET_SECONDS = 0.7  # this much quiet after speech ends the sentence
EARLY_SECONDS = 0.25  # this much quiet is a pause: start transcribing in case the sentence is over
MAX_SECONDS = 20.0
LOCAL_MODEL = "base.en"  # tiny.en heard "Open Chrome" as "Open Curl"; base.en got it, measured


# Held while JevDive talks. Restarting the sound system under an open stream crashes the process.
PLAYING = threading.Lock()


def available() -> bool:
    try:
        import numpy  # noqa: F401
        import sounddevice  # noqa: F401

        return True
    except Exception:
        return False


class SilenceDetector:
    """Says when the speaker pauses ("pause"), speaks again ("resume") and has finished ("done").

    A sentence ends with speech, then QUIET_SECONDS of quiet; a pause is the first EARLY_SECONDS of it.

    Loud and quiet are judged against the room's own noise, tracked as it goes,
    so a fan or traffic does not keep a sentence open until the time limit.
    """

    def __init__(self) -> None:
        self.noise: float | None = None
        self.heard = False
        self.paused = False
        self.quiet_since: float | None = None

    def feed(self, level: float, now: float) -> str | None:
        if self.noise is None:  # capped, in case the first sound is already the user talking
            self.noise = min(level, QUIET_LEVEL)
        speech = max(SPEECH_LEVEL, self.noise * SPEECH_OVER_NOISE)
        quiet = max(QUIET_LEVEL, self.noise * QUIET_OVER_NOISE)
        if level < speech:  # learn the room from everything that is not speech
            rate = 0.3 if level < self.noise else 0.02
            self.noise += (level - self.noise) * rate
        if level > speech:
            resumed = self.paused
            self.heard, self.paused, self.quiet_since = True, False, None
            return "resume" if resumed else None
        if self.heard and level < quiet:
            self.quiet_since = self.quiet_since if self.quiet_since is not None else now
            if now - self.quiet_since >= QUIET_SECONDS:
                self.heard, self.paused, self.quiet_since = False, False, None  # ready for the next sentence
                return "done"
            if not self.paused and now - self.quiet_since >= EARLY_SECONDS:
                self.paused = True
                return "pause"
        return None

    def forget(self) -> None:
        """Drop the sentence under way; what the room sounds like still holds."""
        self.heard, self.paused, self.quiet_since = False, False, None


def input_devices() -> list[str]:
    """Names of the microphones sounddevice can open, each once, in system order.

    The same microphone can appear once per host API (MME and WASAPI on
    Windows, say) under one bare name, and sounddevice refuses a bare name
    that matches several devices. Those entries are qualified with their
    host API ("USB headset, MME"), the form sounddevice resolves uniquely;
    a name only one device carries stays bare.
    """
    import sounddevice as sd

    devices = [(str(d.get("name") or "").strip(), d.get("hostapi"))
               for d in sd.query_devices() if d.get("max_input_channels", 0) > 0]
    devices = [(name, hostapi) for name, hostapi in devices if name]
    counts: dict[str, int] = {}
    for name, _ in devices:
        counts[name] = counts.get(name, 0) + 1
    hostapis: list = []
    if any(count > 1 for count in counts.values()):
        try:
            hostapis = list(sd.query_hostapis())
        except Exception:
            hostapis = []  # no way to tell them apart: keep the bare name once
    names: list[str] = []
    for name, hostapi in devices:
        if counts[name] > 1 and isinstance(hostapi, int) and 0 <= hostapi < len(hostapis):
            api = str(hostapis[hostapi].get("name") or "").strip()
            if api:
                name = f"{name}, {api}"
        if name not in names:
            names.append(name)
    return names


class Recorder:
    def __init__(self, microphone: str = "") -> None:
        self.microphone = microphone  # device name; empty means the system default
        self._chunks: list = []
        self._stream = None
        self._lock = threading.Lock()
        self._open_lock = threading.Lock()  # opening/closing the stream is one owned operation
        self.version = 0  # goes up whenever the speaker goes on after a pause
        self.heard_at = 0.0  # when sound last came in from the microphone
        self.deaf: Callable[[], bool] = lambda: False  # true while JevDive itself is talking

    @property
    def recording(self) -> bool:
        return self._stream is not None

    def start(self, on_level: Callable[[float], None] | None = None, on_done: Callable[[], None] | None = None,
              continuous: bool = False, on_pause: Callable[[bytes, int], None] | None = None) -> None:
        """Record until stop(). on_done fires on its own thread after speech then quiet, or after MAX_SECONDS.

        By default it fires once. With continuous=True it fires after every sentence, and take()
        hands over that sentence while recording goes on. on_pause gets the sentence so far, and
        the version it belongs to, as soon as the speaker pauses.
        """
        import sounddevice as sd

        with self._open_lock:
            if self._stream is not None:
                return  # already recording: never open a second stream over the first
            self._chunks = []
            self.version += 1  # a transcript from before this start can never match again
            self._arm(on_level, on_done, continuous, on_pause, time.monotonic())
            callback = lambda indata, *_: self._chunk(indata, time.monotonic())  # noqa: E731
            try:
                self._stream = self._open(sd, self.microphone or None, callback)
            except Exception:
                if not self.microphone:
                    raise
                # The chosen microphone was unplugged: fall back to the default
                # rather than leaving JevDive deaf.
                logging.getLogger(__name__).warning(
                    "microphone %r could not be opened; using the system default", self.microphone, exc_info=True)
                self._stream = self._open(sd, None, callback)

    @staticmethod
    def _open(sd, device: str | None, callback):
        stream = sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="int16", device=device,
                                callback=callback, blocksize=SAMPLE_RATE // 20)
        try:
            stream.start()
        except Exception:
            stream.close()
            raise
        return stream

    def microphones(self) -> list[str]:
        self.refresh()  # find microphones plugged in since start-up
        return input_devices()

    def _arm(self, on_level, on_done, continuous, on_pause, now: float) -> None:
        self._detector = SilenceDetector()
        self._on_level, self._on_done, self._on_pause = on_level, on_done, on_pause
        self._continuous, self._started, self._fired = continuous, now, False
        self.heard_at = now

    def _chunk(self, indata, now: float) -> None:
        """One block of sound from the microphone; never blocks, since it runs on the audio thread."""
        import numpy as np

        self.heard_at = now
        if self.deaf():  # it must not take its own voice for the user's
            with self._lock:
                self._chunks = []
            self._detector.forget()
            self.version += 1
            self._started = now
            return
        with self._lock:
            self._chunks.append(indata.copy())
        level = float(np.sqrt(np.mean((indata.astype(np.float32) / 32768.0) ** 2)))
        if self._on_level is not None:
            self._on_level(level)
        event = self._detector.feed(level, now)
        if event == "resume":
            self.version += 1
        elif event == "pause" and self._on_pause is not None:
            _later(self._on_pause, self._peek(), self.version)
        if event == "done" or now - self._started > MAX_SECONDS:
            self._finish(now)

    def _finish(self, now: float) -> None:
        if self._continuous:  # listen for the next sentence
            self._started = now
        elif self._fired:
            return
        self._fired = True
        if self._on_done is not None:
            _later(self._on_done)

    def refresh(self) -> None:
        """Forget the list of microphones read at start-up, so one plugged in since is found."""
        if self._stream is not None or not PLAYING.acquire(blocking=False):
            return
        try:
            import sounddevice as sd

            sd._terminate()
            sd._initialize()
        except Exception:
            logging.getLogger(__name__).warning("could not refresh the microphone list", exc_info=True)
        finally:
            PLAYING.release()

    def _peek(self) -> bytes:
        import numpy as np

        with self._lock:
            chunks = list(self._chunks)
        return to_wav(np.concatenate(chunks).tobytes()) if chunks else to_wav(b"")

    def take(self) -> bytes:
        """The audio recorded since the last take(), as a WAV file; recording goes on."""
        import numpy as np

        with self._lock:
            chunks, self._chunks = self._chunks, []
        audio = np.concatenate(chunks) if chunks else np.zeros((0, 1), dtype="int16")
        return to_wav(audio.tobytes())

    def stop(self) -> bytes:
        """Stop recording and return the audio as a WAV file."""
        import numpy as np

        with self._open_lock:
            stream, self._stream = self._stream, None
            if stream is not None:
                stream.stop()
                stream.close()
        with self._lock:
            audio = np.concatenate(self._chunks) if self._chunks else np.zeros((0, 1), dtype="int16")
        return to_wav(audio.tobytes())


def _later(fn: Callable, *args) -> None:
    """Run fn on its own thread: the audio callback must never wait, nor stop its own stream."""
    threading.Thread(target=fn, args=args, daemon=True).start()


def to_wav(pcm16: bytes, rate: int = SAMPLE_RATE) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm16)
    return buf.getvalue()


def transcribe(client, model: str, wav: bytes) -> str:
    result = client.audio.transcriptions.create(model=model, file=("speech.wav", wav, "audio/wav"))
    return (getattr(result, "text", "") or "").strip()


def local_available() -> bool:
    try:
        import faster_whisper  # noqa: F401

        return True
    except Exception:
        return False


class LocalWhisper:
    """Whisper on the CPU. Load it ahead of time; the first load downloads about 140 MB once."""

    def __init__(self, model: str = LOCAL_MODEL) -> None:
        self.name = model
        self._model = None
        self._lock = threading.Lock()

    def load(self):
        with self._lock:
            if self._model is None:
                from faster_whisper import WhisperModel

                threads = min(8, os.cpu_count() or 4)  # measured: 8 threads 0.80 s, 16 threads 0.78 s
                self._model = WhisperModel(self.name, device="cpu", compute_type="int8", cpu_threads=threads)
            return self._model

    def warm(self) -> None:
        """Load and run once, so the first real command is as fast as the rest (1.3 s -> 0.8 s)."""
        import numpy as np

        segments, _ = self.load().transcribe(np.zeros(SAMPLE_RATE, dtype=np.float32), language="en", beam_size=1)
        list(segments)

    def transcribe(self, wav: bytes) -> str:
        import numpy as np

        with wave.open(io.BytesIO(wav)) as w:
            pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
        if pcm.size < SAMPLE_RATE // 4:  # under a quarter second: nothing said
            return ""
        segments, _ = self.load().transcribe(
            pcm.astype(np.float32) / 32768.0, language="en", beam_size=1,
            without_timestamps=True, condition_on_previous_text=False, vad_filter=True,
        )
        return " ".join(s.text.strip() for s in segments).strip()
