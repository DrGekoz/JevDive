"""Speech to text on this PC with NVIDIA Parakeet TDT 0.6B v3, run by ONNX Runtime on the CPU.

It hears commands better than Whisper base.en and is about as quick (see the README for
the numbers). The model is about 670 MB: it is fetched once, in the background, from one
pinned revision, and every file is checked against its SHA-256 before it is used. Until
then the engine keeps using Whisper. After that nothing leaves the PC to transcribe.
Needs the voice extra (onnx-asr).
"""

from __future__ import annotations

import hashlib
import io
import logging
import os
import threading
import urllib.request
import wave
from pathlib import Path
from typing import Callable

log = logging.getLogger("jevdive.parakeet")

NAME = "parakeet-tdt-0.6b-v3"
REPO = "istupakov/parakeet-tdt-0.6b-v3-onnx"
REVISION = "12905fe4f1766394867ef901b8ef4673a1f4fe2b"
FILES = {  # name: (bytes, sha256); every size and hash below was checked against this revision
    "config.json": (221, "eaab520009b972fb278a2ecdadb80661031aac7d14cda8b23b6a89eefe1ddd1c"),
    "vocab.txt": (93939, "d58544679ea4bc6ac563d1f545eb7d474bd6cfa467f0a6e2c1dc1c7d37e3c35d"),
    "decoder_joint-model.int8.onnx": (30045854, "f47653b884df8e3ff8fb8153140398c2e3cbc76ef90d1265e2051041e6822c2c"),
    "encoder-model.int8.onnx": (636386400, "e8d4ad9e39f32d3fa75d7b688bd125fb9e4e471f84ef633254d8407982c80642"),
}
THREADS = 4  # more threads were no faster, measured
SAMPLE_RATE = 16000
CHUNK = 1 << 20


def folder() -> Path:
    root = os.environ.get("JEVDIVE_MODELS_DIR")
    base = Path(root).expanduser() if root else Path.home() / ".jevdive" / "models"
    return base / "parakeet-tdt-0.6b-v3-int8"


def runtime_available() -> bool:
    try:
        import onnx_asr  # noqa: F401

        return True
    except Exception:
        return False


def installed() -> bool:
    return all((folder() / name).is_file() and (folder() / name).stat().st_size == size
               for name, (size, _) in FILES.items())


def install(opener: Callable = urllib.request.urlopen) -> None:
    """Fetch every missing file, checking its hash; a file that fails the check is never kept."""
    folder().mkdir(parents=True, exist_ok=True)
    for name, (size, sha) in FILES.items():
        dest = folder() / name
        if dest.is_file() and dest.stat().st_size == size:
            continue
        part = dest.with_name(dest.name + ".part")
        digest = hashlib.sha256()
        try:
            with opener(f"https://huggingface.co/{REPO}/resolve/{REVISION}/{name}") as response, open(part, "wb") as out:
                while chunk := response.read(CHUNK):
                    out.write(chunk)
                    digest.update(chunk)
            if digest.hexdigest() != sha:
                raise RuntimeError(f"{name} did not match its checksum; not using it")
            part.replace(dest)  # only a file that passed the check gets its name, so installed() trusts sizes
        finally:
            part.unlink(missing_ok=True)
        log.info("speech model: %s fetched", name)


class Parakeet:
    """The same interface as voice.LocalWhisper: warm(), then transcribe(wav)."""

    def __init__(self) -> None:
        self.name = NAME
        self._asr = None
        self._lock = threading.Lock()

    def load(self):
        with self._lock:
            if self._asr is None:
                import onnx_asr
                import onnxruntime as ort

                options = ort.SessionOptions()
                options.intra_op_num_threads = min(THREADS, os.cpu_count() or 1)
                self._asr = onnx_asr.load_model("nemo-conformer-tdt", str(folder()), quantization="int8",
                                                sess_options=options, providers=["CPUExecutionProvider"])
            return self._asr

    def warm(self) -> None:
        import numpy as np

        self.load().recognize(np.zeros(SAMPLE_RATE, dtype=np.float32), sample_rate=SAMPLE_RATE)

    def transcribe(self, wav: bytes) -> str:
        import numpy as np

        with wave.open(io.BytesIO(wav)) as w:
            pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
        if pcm.size < SAMPLE_RATE // 4:  # under a quarter second: nothing said
            return ""
        return str(self.load().recognize(pcm.astype(np.float32) / 32768.0, sample_rate=SAMPLE_RATE)).strip()
