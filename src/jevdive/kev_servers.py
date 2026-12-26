"""Local decision-model servers: the supervisor behind the "Kev" providers.

One server runs at a time, on the port its model declares:

* ``llama`` models (Kev-4B Artemis, 9B, 27B GGUFs) run on the managed CUDA
  llama-server through :func:`jevdive.gpu.require_llama_server` and
  :func:`jevdive.gpu.llama_args` - every layer on CUDA0, never the CPU, with
  ``-c 8192 -ub 4096 -b 4096`` on an 8 GB card and a wider context when the
  model asks for one.
* ``kev-serve`` (Kev-0.8B) and ``cua-s1`` (Cua-S1-4B) run their own commands.
  kev.serve is started with the interpreter that has ``kev`` installed (see
  ``python=``) and ``--run`` naming its checkpoint or Hub id, and it is watched
  through ``GET /v1/models`` because it has no ``/health``.

Selecting a model stops the one that is running and waits for its VRAM to come
back before starting the next. A server that exits on its own is restarted once;
if it exits again it is marked ``unhealthy`` so the fallback chain moves on. The
running server's System One endpoint (``http://127.0.0.1:<port>``) is what the
chain's ``kev`` provider talks to.
"""

from __future__ import annotations

import subprocess
import sys
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Literal

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

Kind = Literal["llama", "kev-serve", "cua-s1"]


@dataclass(frozen=True)
class LocalDecisionModel:
    """One local decision model the supervisor can run."""

    id: str
    label: str
    kind: Kind = "llama"
    filename: str = ""  # the GGUF under the models folder (llama)
    port: int = 8010
    context: int = 8192
    batch: int = 4096
    ubatch: int = 4096
    draft: str = ""  # optional drafter GGUF for speculative decoding
    spec_type: str = ""  # dflash | mtp | dspark | dflash2 | lilicorr
    run: str = ""  # kev-serve: the checkpoint directory or Hub id passed as --run
    command: tuple[str, ...] = ()  # kev-serve / cua-s1: argv with {python}, {port}, {model}
    min_vram_gb: float = 0.0
    # where the Download button on the model's row fetches the GGUF from: the Hugging Face
    # repository and the file inside it (the file lands in the models folder as ``filename``)
    repo: str = ""
    repo_file: str = ""


DEFAULT_MODELS: tuple[LocalDecisionModel, ...] = (
    LocalDecisionModel(
        "kev-4b",
        "Kev-4B Artemis (Q4_K_M)",
        "llama",
        "kev-4b-artemis-q4_k_m.gguf",
        port=8010,
        min_vram_gb=3.2,
        repo="turintech/Kev-4B-Artemis-GGUF",
        repo_file="Kev-4B-Artemis-Q4_K_M.gguf",
    ),
    LocalDecisionModel(
        "kev-9b",
        "Kev-9B (Q4_K_M)",
        "llama",
        "kev-9b-q4_k_m.gguf",
        port=8010,
        context=8192,
        min_vram_gb=6.0,
        repo="ggml-org/Kev-9B-GGUF",
        repo_file="Kev-9B-Q4_K_M.gguf",
    ),
    LocalDecisionModel(
        "kev-27b",
        "Kev-27B (Q4_K_M)",
        "llama",
        "kev-27b-q4_k_m.gguf",
        port=8010,
        context=4096,
        min_vram_gb=16.0,
        repo="mradermacher/kev-27b-GGUF",
        repo_file="kev-27b.Q4_K_M.gguf",
    ),
    LocalDecisionModel(
        "kev-0.8b",
        "Kev-0.8B (kev.serve)",
        "kev-serve",
        port=8010,
        run="jaredpalmer/kev-0.8b",
        command=("{python}", "-m", "kev.serve", "--run", "{model}", "--port", "{port}"),
    ),
    LocalDecisionModel(
        "cua-s1",
        "Cua-S1-4B",
        "cua-s1",
        port=8012,
        command=("cua_s1", "serve", "--model", "{model}", "--port", "{port}"),
    ),
)

# The small local model a crashed one falls back to (Kev-4B -> Kev-0.8B).
FALLBACK_MODEL_ID = "kev-0.8b"


@dataclass
class ServerState:
    model: LocalDecisionModel | None = None
    process: subprocess.Popen | None = None
    state: str = "stopped"  # stopped | starting | running | restarting | unhealthy
    restarts: int = 0
    last_error: str = ""
    path: str = ""
    port: int = 0


def health_path(kind: str) -> str:
    """The GET that says a server of this kind is up: kev.serve has no /health."""
    return "/v1/models" if kind == "kev-serve" else "/health"


def _http_health(port: int, path: str = "/health", timeout: float = 2.0) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=timeout) as response:
            return response.status == 200
    except Exception:
        return False


def _vram_free_mb() -> int | None:
    """Free VRAM in MiB from nvidia-smi, or None when it cannot be read."""
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=20,
            creationflags=CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    try:
        return int(result.stdout.strip().splitlines()[0])
    except (ValueError, IndexError):
        return None


class KevSupervisor:
    """Starts, stops and watches one local decision-model server at a time."""

    def __init__(
        self,
        *,
        models: Iterable[LocalDecisionModel] = DEFAULT_MODELS,
        models_dir: str | Path | None = None,
        health: Callable[[int], bool] | None = None,
        python: str | None = None,
        popen: Callable[..., subprocess.Popen] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        vram_free_mb: Callable[[], int | None] | None = None,
        on_state: Callable[[dict], None] | None = None,
        start_timeout: float = 120.0,
        vram_wait: float = 30.0,
    ) -> None:
        self.models = tuple(models)
        self.models_dir = Path(models_dir) if models_dir else None
        self._health = health  # None: ask the model kind's own health path
        self.python = python or sys.executable  # the interpreter kev.serve runs with
        self._popen = popen or subprocess.Popen
        self._sleep = sleep
        self._clock = clock
        self._vram_free_mb = vram_free_mb or _vram_free_mb
        self.on_state = on_state
        self.start_timeout = start_timeout
        self.vram_wait = vram_wait
        self.current = ServerState()

    # -- what the UI and the chain see -------------------------------------------

    def spec(self, model_id: str) -> LocalDecisionModel:
        for model in self.models:
            if model.id == model_id:
                return model
        raise ValueError(f"unknown local decision model {model_id!r} ({', '.join(m.id for m in self.models)})")

    def status(self) -> dict:
        state = self.current
        return {
            "state": state.state,
            "model": state.model.id if state.model else "",
            "label": state.model.label if state.model else "",
            "port": state.port,
            "restarts": state.restarts,
            "error": state.last_error,
        }

    def provider(self) -> dict | None:
        """The System One provider entry for the running server, for the chain."""
        state = self.current
        if state.state != "running" or state.model is None:
            return None
        return {"name": "kev", "base_url": f"http://127.0.0.1:{state.port}", "model": state.model.id}

    def _set(self, **fields) -> None:
        for name, value in fields.items():
            setattr(self.current, name, value)
        if self.on_state is not None:
            self.on_state(self.status())

    # -- starting and stopping ----------------------------------------------------

    def argv(self, spec: LocalDecisionModel, path: Path | None) -> list[str]:
        if spec.kind == "llama":
            from jevdive import gpu

            exe = gpu.require_llama_server()  # the CUDA build with a visible GPU, or a GpuError
            if path is None:
                raise ValueError(f"{spec.label} has no model file")
            return [
                str(exe),
                *gpu.llama_args(
                    path,
                    port=spec.port,
                    context=spec.context,
                    batch=spec.batch,
                    ubatch=spec.ubatch,
                    draft=spec.draft or None,
                    spec_type=spec.spec_type or None,
                ),
            ]
        if not spec.command:
            raise ValueError(f"{spec.label} has no command to run")
        values = {"python": self.python, "port": str(spec.port), "model": str(path) if path is not None else spec.run}
        return [part.format(**values) for part in spec.command]

    def _require_complete(self, path: Path, spec: LocalDecisionModel, *, what: str = "model") -> None:
        """Refuse a GGUF that does not hold everything its header describes.

        A resumed download can be a stub or a half-written file. llama-server only says
        "failed to load model", minutes later, with stderr on DEVNULL, so the header is
        read here first and the file is refused while the reason is still visible.
        """
        from jevdive import gguf

        if path.suffix.lower() != ".gguf":
            return  # a converted checkpoint directory is not a GGUF file
        info = gguf.check_file(path)
        if not info.ok:
            raise ValueError(f"{spec.label} cannot start: the {what} {gguf.describe(info)}")

    def _is_up(self, spec: LocalDecisionModel, port: int) -> bool:
        if self._health is not None:
            return self._health(port)
        return _http_health(port, health_path(spec.kind))

    def start(self, model_id: str, *, path: str | Path | None = None) -> dict:
        spec = self.spec(model_id)
        if self.current.process is not None and self.current.process.poll() is None:
            self.stop()
        if self.current.state == "unhealthy":
            self.current.restarts = 0  # a fresh, explicit start gets its own one-restart budget
        model_path: Path | None = None
        if path is not None:
            model_path = Path(path)
        elif spec.kind == "llama" and spec.filename and self.models_dir is not None:
            model_path = self.models_dir / spec.filename
        if spec.kind == "llama" and (model_path is None or not model_path.exists()):
            raise ValueError(f"{spec.label} is not downloaded yet: {model_path or spec.filename}")
        if spec.kind == "llama" and model_path is not None:
            self._require_complete(model_path, spec)
            draft = Path(spec.draft) if spec.draft else None
            if draft is not None and draft.exists():
                self._require_complete(draft, spec, what="drafter")
        argv = self.argv(spec, model_path)
        self._set(model=spec, state="starting", port=spec.port, path=str(model_path or ""), last_error="")
        proc = self._popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW,
        )
        self.current.process = proc
        deadline = self._clock() + self.start_timeout
        while self._clock() < deadline:
            if proc.poll() is not None:
                message = f"the server exited with code {proc.returncode} before it was ready"
                self._set(process=None, state="unhealthy", last_error=message)
                raise RuntimeError(message)
            if self._is_up(spec, spec.port):
                self._set(state="running")
                return self.status()
            self._sleep(0.5)
        self.stop()
        message = f"the server did not answer on port {spec.port} within {int(self.start_timeout)} s"
        self._set(state="unhealthy", last_error=message)
        raise RuntimeError(message)

    def stop(self) -> dict:
        proc = self.current.process
        self.current.process = None
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()
        self._set(model=None, state="stopped", port=0, path="")
        return self.status()

    def _wait_for_vram(self, released_gb: float) -> bool:
        """Wait until the VRAM a stopped llama-server held is free again."""
        if released_gb <= 0:
            return True
        deadline = self._clock() + self.vram_wait
        while self._clock() < deadline:
            free = self._vram_free_mb()
            if free is None or free >= released_gb * 1024:
                return True
            self._sleep(0.5)
        return False

    def select(self, model_id: str, *, path: str | Path | None = None) -> dict:
        """Make model_id the running server: stop the old one, wait for VRAM, start this one."""
        spec = self.spec(model_id)
        current = self.current
        if (
            current.model is not None
            and current.model.id == spec.id
            and current.state == "running"
            and current.process is not None
            and current.process.poll() is None
        ):
            return self.status()
        previous = current.model
        if current.process is not None or current.state in ("running", "starting", "restarting"):
            self.stop()
            if previous is not None and previous.kind == "llama":
                self._wait_for_vram(previous.min_vram_gb)
        self.current.restarts = 0
        return self.start(model_id, path=path)

    # -- the watchdog --------------------------------------------------------------

    def check(self) -> dict:
        """One watchdog tick: restart a crashed server once, then the small model, then unhealthy."""
        state = self.current
        proc = state.process
        if proc is None or state.state not in ("running", "restarting", "starting"):
            return self.status()
        if proc.poll() is None:
            return self.status()
        code = proc.returncode
        self.current.process = None
        if state.restarts < 1 and state.model is not None:
            self.current.restarts += 1
            self._set(state="restarting", last_error=f"the server exited with code {code}; restarting once")
            try:
                return self.start(state.model.id, path=state.path or None)
            except Exception as error:  # the restart failed too: unhealthy, the chain falls over
                self._set(state="unhealthy", last_error=str(error))
                return self.status()
        fallback = self._fallback_model(state.model)
        if fallback is not None:  # Kev-4B -> Kev-0.8B: the last local step of the default chain
            note = f"the server exited with code {code} again; fell back to {fallback.label}"
            self.current.restarts = 0
            self._set(state="restarting", last_error=note)
            try:
                self.start(fallback.id)
            except Exception as error:
                self._set(state="unhealthy", last_error=str(error))
                return self.status()
            self.current.last_error = note  # the reason stays visible on the row once it is up
            return self.status()
        self._set(state="unhealthy", last_error=f"the server exited with code {code} again; marked unhealthy")
        return self.status()

    def _fallback_model(self, model: LocalDecisionModel | None) -> LocalDecisionModel | None:
        """The small model a failed server falls back to, when it is not already that model."""
        if model is None or model.id == FALLBACK_MODEL_ID:
            return None
        try:
            spec = self.spec(FALLBACK_MODEL_ID)
        except ValueError:
            return None
        if spec.kind == "llama" and spec.filename and self.models_dir is not None and not (self.models_dir / spec.filename).exists():
            return None  # the small GGUF is not downloaded: nothing to fall back to
        return spec

    def shutdown(self) -> None:
        """Stop whatever is running (called when the app exits)."""
        if self.current.process is not None:
            self.stop()
