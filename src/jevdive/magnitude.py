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
import time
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
    engine: str = ""  # the instanceId the service reports ("jevdive" = the engine JevDive started itself)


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
    kind = engine_kind(health())
    engine = f" | engine {kind}" if kind else ""
    return f"Magnitude {state.version or '?'} at {state.address or SERVICE} | active model {active} | {state.models} models{engine}"


# -- the engine JevDive runs itself ------------------------------------------
#
# Magnitude's inference engine is a standalone native binary (magnitude-inference.exe
# plus its NVRTC runtime and model-planning catalog) that Setup installs from
# Magnitude's GitHub release. JevDive starts it as its own sidecar with its own
# model store and cache, so nothing else of Magnitude needs to be installed.

ENGINE_COMPONENT = "magnitude-inference"
ENGINE_PORT = 10100
ENGINE_INSTANCE = "jevdive"


def engine_folder() -> Path | None:
    """Where Setup put the engine, when it is installed."""
    try:
        from jevdive.setup import Setup

        setup = Setup()
        component = setup.component(ENGINE_COMPONENT)
    except Exception:
        return None
    return setup.binary(component).parent.parent if setup.binary(component) else None


def engine_exe() -> Path | None:
    try:
        from jevdive.setup import Setup

        setup = Setup()
        binary = setup.binary(setup.component(ENGINE_COMPONENT))
    except Exception:
        return None
    return binary if binary is not None and binary.exists() else None


def installation_file() -> Path | None:
    """The installation.json the engine is launched with."""
    folder = engine_folder()
    if folder is None:
        return None
    candidate = folder / "installation.json"
    return candidate if candidate.exists() else None


def service_base(port: int = ENGINE_PORT) -> str:
    return f"http://127.0.0.1:{port}"


def health(port: int = ENGINE_PORT, timeout: float = 2.0) -> dict | None:
    """The engine's /health payload, or None when nothing answers."""
    try:
        with urllib.request.urlopen(service_base(port) + "/health", timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8", errors="replace"))
        return payload if isinstance(payload, dict) else None
    except Exception:
        return None


def engine_kind(payload: dict | None) -> str:
    """"bundled" for the engine JevDive starts, "magnitude-service" for Magnitude's own app."""
    if not payload:
        return ""
    if "instanceId" in payload:
        return "bundled" if payload.get("instanceId") == ENGINE_INSTANCE else "bundled-other"
    if payload.get("service") == "magnitude-acn":
        return "magnitude-service"
    return "unknown"


def start_engine(port: int = ENGINE_PORT, *, model_store: str | Path | None = None, cache_root: str | Path | None = None, timeout: float = 120.0) -> subprocess.Popen:
    """Start the bundled engine on 127.0.0.1:<port> and wait until /health answers."""
    exe = engine_exe()
    installation = installation_file()
    if exe is None or installation is None:
        raise MagnitudeError(
            "the Magnitude inference engine is not installed yet: run `jevdive setup install magnitude-inference`"
        )
    from jevdive.setup import data_dir

    home = data_dir() / "magnitude"
    store = Path(model_store) if model_store else home / "models"
    cache = Path(cache_root) if cache_root else home / "cache"
    store.mkdir(parents=True, exist_ok=True)
    cache.mkdir(parents=True, exist_ok=True)
    home.mkdir(parents=True, exist_ok=True)
    log_path = home / "engine.log"
    args = [
        str(exe),
        "serve",
        "--installation",
        str(installation),
        "--bind",
        f"127.0.0.1:{port}",
        "--instance-id",
        ENGINE_INSTANCE,
        "--model-store",
        str(store),
        "--cache-root",
        str(cache),
    ]
    with open(log_path, "ab") as log:
        proc = subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=CREATE_NO_WINDOW,
        )
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise MagnitudeError(f"the Magnitude engine exited during start-up (code {proc.returncode}); see {log_path}")
        if health(port):
            return proc
        time.sleep(0.5)
    proc.terminate()
    raise MagnitudeError(f"the Magnitude engine did not become ready on port {port} within {int(timeout)} s; see {log_path}")


def stop_engine(proc: subprocess.Popen, timeout: float = 10.0) -> None:
    """Stop an engine this process started."""
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout)
    except subprocess.TimeoutExpired:
        proc.kill()


def service_pid(port: int = ENGINE_PORT) -> int | None:
    """The process listening on 127.0.0.1:<port>, when one is."""
    if sys.platform != "win32":
        return None
    try:
        result = subprocess.run(["netstat", "-ano"], capture_output=True, text=True, timeout=20, creationflags=CREATE_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return None
    for line in (result.stdout or "").splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[0].upper() == "TCP" and parts[1].endswith(f":{port}") and parts[3].upper() == "LISTENING":
            try:
                return int(parts[4])
            except ValueError:
                return None
    return None


def _image_of(pid: int) -> str:
    try:
        result = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            timeout=20,
            creationflags=CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    line = (result.stdout or "").strip().splitlines()
    if not line or not line[0].startswith('"'):
        return ""
    return line[0].split('","')[0].strip('"').lower()


def stop_service(port: int = ENGINE_PORT) -> bool:
    """Stop the engine listening on <port>, but only if it is magnitude-inference."""
    pid = service_pid(port)
    if pid is None:
        return False
    image = _image_of(pid)
    if "magnitude-inference" not in image:
        raise MagnitudeError(f"port {port} is held by {image or 'another process'} (pid {pid}), not the Magnitude engine")
    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=30, creationflags=CREATE_NO_WINDOW)
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if health(port, timeout=1.0) is None:
            return True
        time.sleep(0.5)
    return health(port, timeout=1.0) is None


def ensure_engine(port: int = ENGINE_PORT, **kwargs) -> tuple[str, subprocess.Popen | None]:
    """Make sure an engine answers on <port>: reuse one that does, else start ours."""
    payload = health(port)
    if payload:
        return f"already running ({engine_kind(payload)})", None
    return "started", start_engine(port, **kwargs)
