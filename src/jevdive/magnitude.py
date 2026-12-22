"""Magnitude: the local LLM runtime JevDive uses for local text models.

Magnitude is not llama-server. It is its own Rust inference engine that picks the
largest quant which fits this GPU, pairs each model with a drafter for
speculative decoding (MTP, DFlash, DSpark, DFlash2, LiLiCorr), streams experts
from RAM or disk when a model is bigger than VRAM, and serves an
OpenAI-compatible API at http://127.0.0.1:10100/inference/v1. This module is
the one place JevDive talks to it: the provider preset uses :data:`BASE_URL`,
the doctor asks :func:`status`, and ``jevdive magnitude`` exposes the CLI.

The llama.cpp equivalents of those speed-ups (flash attention, KV cache type,
``--spec-type`` with a draft model) live in :func:`jevdive.gpu.llama_args`, so
the local Kev decision servers get the same treatment.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import urllib.request
from dataclasses import dataclass
from pathlib import Path

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

SERVICE = "http://127.0.0.1:10100"
BASE_URL = SERVICE + "/inference/v1"


class MagnitudeError(RuntimeError):
    """The Magnitude service or CLI is not available."""


@dataclass(frozen=True)
class MagnitudeStatus:
    running: bool
    version: str
    active_model: str
    address: str
    models: int


def executable() -> str | None:
    """The magnitude CLI: on PATH, or where its Windows installer puts it."""
    found = shutil.which("magnitude")
    if found:
        return found
    roots = [
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Magnitude CLI",
        Path(os.environ.get("ProgramFiles", "")) / "Magnitude CLI",
    ]
    for root in roots:
        for name in ("magnitude.exe", "magnitude.cmd", "magnitude"):
            candidate = root / name
            if candidate.is_file():
                return str(candidate)
    return None


def _run(args: list[str], timeout: float = 120.0) -> subprocess.CompletedProcess:
    exe = executable()
    if exe is None:
        raise MagnitudeError("the Magnitude CLI is not installed (https://magnitude.run)")
    try:
        return subprocess.run(
            [exe, *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise MagnitudeError(f"magnitude {' '.join(args)} failed: {e}") from e


def _json(args: list[str], timeout: float = 120.0):
    result = _run(args, timeout=timeout)
    text = (result.stdout or "").strip()
    if not text:
        raise MagnitudeError(f"magnitude {' '.join(args)} printed nothing: {(result.stderr or '').strip()[:300]}")
    try:
        return json.loads(text)
    except ValueError as e:
        raise MagnitudeError(f"magnitude {' '.join(args)} did not return JSON: {text[:200]}") from e


def _get(path: str, timeout: float = 4.0) -> dict:
    with urllib.request.urlopen(BASE_URL + path, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8", errors="replace"))


def models() -> list[dict]:
    """Models the service can serve right now (its /inference/v1/models list)."""
    try:
        payload = _get("/models")
    except Exception as e:
        raise MagnitudeError(f"Magnitude is not running on {SERVICE}: {e}") from e
    data = payload.get("data", []) if isinstance(payload, dict) else []
    return [m for m in data if isinstance(m, dict) and m.get("id")]


def available() -> bool:
    try:
        return bool(models())
    except MagnitudeError:
        return False


def status() -> MagnitudeStatus:
    """Service state from `magnitude status`, plus the model list the API serves."""
    running = False
    version = ""
    active = ""
    address = ""
    try:
        text = (_run(["status"], timeout=30).stdout or "")
    except MagnitudeError:
        text = ""
    for line in text.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) != 2:
            continue
        key, value = parts[0].lower(), parts[1].strip()
        if key == "runtime":
            running = value.lower().startswith("ready")
        elif key == "version":
            version = value
        elif key == "active" and value.lower().startswith("model"):
            active = value[5:].strip()
        elif key == "address":
            address = value
    try:
        listed = len(models())
    except MagnitudeError:
        listed = 0
    return MagnitudeStatus(running=running, version=version, active_model=active, address=address, models=listed)


def default_model() -> str | None:
    """The model id for the model the service has loaded, else its first model."""
    try:
        listed = models()
    except MagnitudeError:
        return None
    active = status().active_model
    name = active.split(" (")[0].strip().lower() if active else ""
    if name:
        for m in listed:
            if str(m.get("name", "")).strip().lower() == name:
                return m["id"]
    return listed[0]["id"] if listed else None


def recommend() -> list[dict]:
    """Magnitude's hardware-ranked recommendations for this computer."""
    payload = _json(["models", "recommend", "--json"])
    rows = payload.get("models", []) if isinstance(payload, dict) else []
    return [r for r in rows if isinstance(r, dict)]


def set_drafter(model_id: str, drafter: str = "auto") -> dict:
    """Pair a model with a drafter ('auto', 'none', 'built-in', an id, HF ref or GGUF path)."""
    return _json(["models", "drafter", model_id, drafter, "--json"], timeout=300)


def load(model_id: str) -> dict:
    """Load a model (and its drafter) for inference."""
    return _json(["models", "load", model_id, "--json"], timeout=600)


def stop(model_id: str | None = None) -> dict:
    args = ["models", "stop"] + ([model_id] if model_id else []) + ["--json"]
    return _json(args, timeout=120)


def describe(state: MagnitudeStatus | None = None) -> str:
    state = state or status()
    if not state.running:
        return f"Magnitude service is not running on {SERVICE} (start it with `magnitude serve` or the desktop app)"
    active = state.active_model or "no model loaded"
    return f"Magnitude {state.version or '?'} at {state.address or SERVICE} | active model {active} | {state.models} models"
