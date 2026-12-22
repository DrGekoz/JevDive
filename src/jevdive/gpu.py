"""GPU-only local inference.

JevDive runs local models on the GPU and never on the CPU. Every place that
starts a local model (the Kev llama-server supervisor, benchmarks, the Setup
check) goes through this module, so there is one rule:

* a CUDA device must be present (``nvidia-smi`` reports an NVIDIA GPU), and
* the installed ``llama-server`` must be the CUDA build that lists that device.

When either is missing, :func:`require_gpu` / :func:`require_llama_server` raise
:class:`GpuError` with a sentence the user can act on. Nothing here ever falls
back to a CPU-only path: ``-ngl 99`` and ``--device CUDA0`` are always part of
the launch arguments, so a CPU build cannot be asked to run "quietly".
"""

from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# llama-server flags that put every layer on the GPU. Both are always passed:
# -ngl 99 alone is accepted (and ignored) by the CPU build, which is exactly
# the silent CPU fallback this module exists to prevent.
GPU_LAYERS = "99"
DEVICE = "CUDA0"
DEFAULT_CONTEXT = 8192

# The speculative-decoding methods Magnitude pairs models with, and the llama.cpp
# --spec-type each one maps to (taken from Magnitude's llama.cpp bench adapter,
# inference/evaluation/bench/src/magnitude_bench/adapters/llama_cpp.py).
SPECULATION = {
    "mtp": "draft-mtp",
    "dflash": "draft-dflash",
    "dflash2": "draft-dflash2",
    "dspark": "draft-dspark",
    "lilicorr": "draft-lilicorr",
}
DRAFT_PROPOSALS = 3  # --spec-draft-n-max default in Magnitude's llama.cpp setup


class GpuError(RuntimeError):
    """No usable GPU, or the installed llama-server cannot use it."""


@dataclass(frozen=True)
class Gpu:
    name: str
    vram_mb: int
    driver: str


@dataclass(frozen=True)
class GpuStatus:
    """What the doctor and the Settings panel show."""

    requested: str  # "cuda"
    available: bool
    gpu: Gpu | None
    reason: str  # why it is not available, empty when it is
    llama_server: str  # path to llama-server.exe, empty when not installed
    llama_cuda_build: bool
    llama_devices: tuple[str, ...]
    cpu_fallback: bool = False  # there is no CPU path; kept explicit for the UI


def _run(argv: list[str], timeout: float = 20.0) -> subprocess.CompletedProcess:
    return subprocess.run(
        argv,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=CREATE_NO_WINDOW,
    )


def detect_gpu() -> Gpu | None:
    """The first NVIDIA GPU according to nvidia-smi, or None when there is none."""
    try:
        result = _run(["nvidia-smi", "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader,nounits"])
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    for line in result.stdout.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 3 and parts[0]:
            try:
                vram = int(float(parts[1]))
            except ValueError:
                vram = 0
            return Gpu(name=parts[0], vram_mb=vram, driver=parts[2])
    return None


def require_gpu() -> Gpu:
    """The GPU, or a GpuError that says why local models cannot run."""
    gpu = detect_gpu()
    if gpu is None:
        raise GpuError(
            "no NVIDIA GPU found: JevDive runs local models on the GPU only and will not fall back to the CPU "
            "(install a CUDA-capable NVIDIA driver, or pick a hosted decision provider instead)"
        )
    return gpu


def llama_devices(exe: Path) -> tuple[str, ...]:
    """The compute devices the installed llama-server reports via --list-devices."""
    try:
        result = _run([str(exe), "--list-devices"])
    except (OSError, subprocess.TimeoutExpired):
        return ()
    devices: list[str] = []
    started = False
    for line in (result.stdout + "\n" + result.stderr).splitlines():
        text = line.strip()
        if "available devices" in text.lower():
            started = True
            continue
        if started and text and not text.lower().startswith("(none)"):
            devices.append(text)
    return tuple(devices)


def is_cuda_build(exe: Path) -> bool:
    """True when a CUDA backend sits next to llama-server.exe (ggml-cuda*.dll)."""
    folder = exe.parent
    if not folder.is_dir():
        return False
    return any(p.name.lower().startswith("ggml-cuda") for p in folder.iterdir())


def llama_server_exe() -> Path | None:
    """The managed llama-server.exe, when it is installed."""
    try:
        from jevdive.setup import Setup

        return Setup().binary(Setup().component("llama-server"))
    except Exception:
        return None


def require_llama_server(exe: Path | None = None) -> Path:
    """The managed llama-server.exe, proven to be the CUDA build with a visible GPU."""
    path = Path(exe) if exe is not None else llama_server_exe()
    if path is None or not path.exists():
        raise GpuError("llama-server is not installed yet: run `jevdive setup install llama-server` (the CUDA build)")
    if not is_cuda_build(path):
        raise GpuError(
            f"{path} is the CPU build of llama-server: JevDive needs the CUDA build "
            "(`jevdive setup install llama-server` replaces it)"
        )
    devices = llama_devices(path)
    if not any(d.upper().startswith("CUDA") for d in devices):
        raise GpuError(
            f"{path} lists no CUDA device ({', '.join(devices) or 'none'}): check the NVIDIA driver, "
            "JevDive will not run local models on the CPU"
        )
    require_gpu()
    return path


def llama_args(
    model: str | Path,
    *,
    port: int = 8010,
    context: int = DEFAULT_CONTEXT,
    batch: int | None = None,
    ubatch: int | None = None,
    draft: str | Path | None = None,
    spec_type: str | None = None,
    draft_proposals: int = DRAFT_PROPOSALS,
    kv_cache: str = "f16",
    extra: Iterable[str] = (),
) -> list[str]:
    """Arguments for llama-server: every layer on CUDA0, never CPU offload.

    The speed flags are the ones Magnitude's llama.cpp adapter uses: flash
    attention on, continuous batching, an explicit KV cache type, and when a
    drafter is given, speculative decoding with its proposals capped.
    ``spec_type`` takes a Magnitude method name (mtp, dflash, dflash2, dspark,
    lilicorr) or a raw llama.cpp value such as ``draft-dflash``.
    """
    args = [
        "-m",
        str(model),
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--device",
        DEVICE,
        "--gpu-layers",
        GPU_LAYERS,
        "-c",
        str(context),
        "--flash-attn",
        "on",
        "--cont-batching",
        "--cache-type-k",
        kv_cache,
        "--cache-type-v",
        kv_cache,
    ]
    if batch:
        args += ["-b", str(batch)]
    if ubatch:
        args += ["-ub", str(ubatch)]
    args += speculation_args(draft=draft, spec_type=spec_type, draft_proposals=draft_proposals)
    args += list(extra)
    return args


def speculation_args(
    *,
    draft: str | Path | None = None,
    spec_type: str | None = None,
    draft_proposals: int = DRAFT_PROPOSALS,
) -> list[str]:
    """llama.cpp speculative-decoding flags for a drafter (empty without one)."""
    if draft is None and not spec_type:
        return []
    method = (spec_type or "dflash").strip().lower()
    kind = SPECULATION.get(method, method)
    if not kind.startswith("draft-"):
        raise GpuError(f"unknown speculative method {spec_type!r} (use one of {', '.join(SPECULATION)})")
    args = ["--spec-type", kind, "--spec-draft-n-max", str(draft_proposals)]
    if draft is not None:
        args += ["--model-draft", str(draft), "--n-gpu-layers-draft", GPU_LAYERS]
    return args


def status(exe: Path | None = None) -> GpuStatus:
    """Everything the doctor and Settings need, without raising."""
    gpu = detect_gpu()
    path = Path(exe) if exe is not None else llama_server_exe()
    exe_text = str(path) if path is not None and path.exists() else ""
    cuda_build = bool(exe_text) and is_cuda_build(Path(exe_text))
    devices = llama_devices(Path(exe_text)) if exe_text else ()
    reason = ""
    if gpu is None:
        reason = "no NVIDIA GPU found (nvidia-smi missing or reports no GPU)"
    elif not exe_text:
        reason = "llama-server is not installed (run `jevdive setup install llama-server`)"
    elif not cuda_build:
        reason = "the installed llama-server is the CPU build"
    elif not any(d.upper().startswith("CUDA") for d in devices):
        reason = "llama-server lists no CUDA device"
    return GpuStatus(
        requested="cuda",
        available=gpu is not None and cuda_build and any(d.upper().startswith("CUDA") for d in devices),
        gpu=gpu,
        reason=reason,
        llama_server=exe_text,
        llama_cuda_build=cuda_build,
        llama_devices=devices,
        cpu_fallback=False,
    )


def describe(state: GpuStatus | None = None) -> str:
    """One-line summary for `jevdive gpu` and the doctor."""
    state = state or status()
    gpu = f"{state.gpu.name} ({state.gpu.vram_mb} MB, driver {state.gpu.driver})" if state.gpu else "none"
    build = "CUDA" if state.llama_cuda_build else ("CPU build" if state.llama_server else "not installed")
    devices = ", ".join(state.llama_devices) or "none"
    line = f"GPU {gpu} | llama-server {build} | devices {devices} | CPU fallback off"
    if not state.available and state.reason:
        line += f" | {state.reason}"
    return line
