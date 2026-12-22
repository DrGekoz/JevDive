"""jevdive-stt: Handy's headless speech-to-text sidecar and its line protocol.

The sidecar (the Handy fork, built as ``jevdive-stt.exe``) speaks one JSON
object per line on stdout::

    {"type": "partial", "text": "...", "model": "<id>", "t": 12.34}
    {"type": "final",   "text": "...", "model": "<id>", "t": 13.01}

and takes two line commands on stdin: ``stop`` and ``select-model <id>``. A model
without streaming support falls back to the batch path,
``jevdive-stt --transcribe-file <wav> --model <id> --jsonl``, which still ends in
one ``final`` line.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
from collections import deque
from pathlib import Path
from typing import Any, Callable

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
BINARY = "jevdive-stt.exe" if os.name == "nt" else "jevdive-stt"


class SidecarError(RuntimeError):
    """jevdive-stt is missing, refused to start, or exited badly."""


def binary() -> Path | None:
    """jevdive-stt from JevDive's Setup folder, else JEVDIVE_STT_BIN, else PATH."""
    try:
        from jevdive.setup import Setup

        candidate = Setup().path_for("jevdive-stt") / BINARY
        if candidate.is_file():
            return candidate
    except Exception:
        pass
    override = os.environ.get("JEVDIVE_STT_BIN", "").strip()
    if override and Path(override).is_file():
        return Path(override)
    found = shutil.which(BINARY) or shutil.which("jevdive-stt")
    return Path(found) if found else None


def installed() -> bool:
    return binary() is not None


class Sidecar:
    """One jevdive-stt process: events out on stdout, commands in on stdin."""

    def __init__(
        self,
        model: str,
        *,
        on_event: Callable[[dict], None] | None = None,
        binary_path: str | Path | None = None,
        extra_args: tuple[str, ...] = (),
        popen: Callable[..., subprocess.Popen] | None = None,
    ) -> None:
        self.model = model
        self.on_event = on_event or (lambda event: None)
        self.binary = Path(binary_path) if binary_path else binary()
        self.extra_args = tuple(extra_args)
        self._popen = popen or subprocess.Popen
        self.proc: subprocess.Popen | None = None
        self.last_error = ""
        self.stderr_tail: deque[str] = deque(maxlen=50)  # drained so a full pipe can never stall the sidecar

    def argv(self) -> list[str]:
        if self.binary is None:
            raise SidecarError("jevdive-stt is not installed: run `jevdive setup install jevdive-stt`")
        return [str(self.binary), "--stream-jsonl", "--model", self.model, *self.extra_args]

    def start(self) -> "Sidecar":
        if self.running():
            return self
        self.proc = self._popen(
            self.argv(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=CREATE_NO_WINDOW,
        )
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._drain, daemon=True).start()
        return self

    def _drain(self) -> None:
        """Keep reading stderr: the sidecar logs every load and utterance there, and a pipe nobody
        reads fills up and blocks the writer."""
        proc = self.proc
        stream = proc.stderr if proc is not None else None
        if stream is None:
            return
        try:
            for line in stream:
                text = line.strip()
                if text:
                    self.stderr_tail.append(text)
        except (OSError, ValueError):
            pass

    def _read(self) -> None:
        proc = self.proc
        stream = proc.stdout if proc is not None else None
        if stream is None:
            return
        for line in stream:
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict):
                self.on_event(event)

    def send(self, command: str) -> bool:
        """Write one line command (``stop``, ``select-model <id>``) to the sidecar."""
        proc = self.proc
        if proc is None or proc.stdin is None or proc.poll() is not None:
            return False
        try:
            proc.stdin.write(command.rstrip("\n") + "\n")
            proc.stdin.flush()
            return True
        except (OSError, ValueError) as error:
            self.last_error = str(error)
            return False

    def select_model(self, model_id: str) -> bool:
        ok = self.send(f"select-model {model_id}")
        if ok:
            self.model = model_id
        return ok

    def stop(self, timeout: float = 5.0) -> None:
        """Ask for stop on stdin, close it, wait, and kill only if it hangs."""
        proc, self.proc = self.proc, None
        if proc is None:
            return
        if proc.poll() is None:
            try:
                if proc.stdin is not None:
                    proc.stdin.write("stop\n")
                    proc.stdin.flush()
                    proc.stdin.close()
            except (OSError, ValueError):
                pass
            try:
                proc.wait(timeout)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(2)
                except subprocess.TimeoutExpired:
                    pass

    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def status(self) -> dict[str, Any]:
        proc = self.proc
        running = self.running()
        code = proc.poll() if proc is not None else None
        error = self.last_error
        if not running and not error and code not in (None, 0):
            error = (self.stderr_tail[-1] if self.stderr_tail else f"jevdive-stt exited with {code}")[:300]
        return {
            "installed": self.binary is not None,
            "running": running,
            "model": self.model,
            "exit_code": code,
            "error": error,
        }


def transcribe_file(
    wav: str | Path,
    model: str,
    *,
    binary_path: str | Path | None = None,
    timeout: float = 120.0,
    runner: Callable[..., Any] | None = None,
) -> str:
    """The batch path for a model without streaming support: one final line back."""
    path = Path(binary_path) if binary_path else binary()
    if path is None:
        raise SidecarError("jevdive-stt is not installed: run `jevdive setup install jevdive-stt`")
    run = runner or subprocess.run
    completed = run(
        [str(path), "--transcribe-file", str(wav), "--model", model, "--jsonl"],
        capture_output=True,
        text=True,
        timeout=timeout,
        creationflags=CREATE_NO_WINDOW,
    )
    text = ""
    for line in (completed.stdout or "").splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") == "final":
            text = str(event.get("text") or "")
    if not text and (completed.stdout or "").strip():
        text = completed.stdout.strip()
    code = getattr(completed, "returncode", 0)
    if code not in (0, None) and not text:
        raise SidecarError((completed.stderr or "").strip()[:300] or f"jevdive-stt exited with {code}")
    return text
