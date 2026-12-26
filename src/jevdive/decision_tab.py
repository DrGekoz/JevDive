"""What the Decision Model tab asks the engine for.

Provider rows with their live status, the ordered chain (read and write), the
Test button's fixed choice request, the local Kev models with a fits-your-GPU
badge, Hugging Face GGUF search and resumable, sha256-checked downloads.

API keys go to the OS keychain (``jevdive.secrets``), never to config.json.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from . import secrets
from .decision import PROVIDERS, build_provider, provider_names
from .decision.fallback import classify
from .decision.models import DecisionRequest, ModelScores, choose
from .decision.request import validate_request

KEY_NAMES = {"typesafe": "typesafe", "drex": "nace", "openjev": "openjev", "huggingface": "huggingface"}

PROVIDER_LABELS = {
    "typesafe": ("TypeSafe Jev", "api", "jev"),
    "drex": ("nace.ai Drex", "api", "drex-max"),
    "openjev": ("OpenJev-compatible endpoint", "api", "kev"),
    "kev": ("Local Kev (this PC)", "local", "kev-4b"),
    "cua-s1": ("Cua-S1-4B (this PC)", "local", "cua-s1"),
    "mock": ("Deterministic mock", "builtin", "mock"),
}

# The last failure each provider gave, so the tab can say "out of credits" or
# "rate limited" without spending another request.
LAST: dict[str, dict[str, Any]] = {}

TEST_REQUEST: dict[str, Any] = {
    "schema": "cua.jev_choice_request_v1",
    "goal": "Which button continues the checkout?",
    "capture_id": "jevdive-test",
    "regions": [],
    "history": [],
    "candidates": [
        {"id": "continue", "description": "Press button “Continue”"},
        {"id": "cancel", "description": "Press button “Cancel”"},
        {"id": "reobserve", "description": "Look again before acting."},
        {"id": "abstain", "description": "Stop without acting."},
    ],
}


def note_failure(provider: str, reason: str, detail: str = "") -> None:
    LAST[provider] = {"reason": reason, "detail": detail[:200], "at": time.time()}


def note_success(provider: str) -> None:
    LAST[provider] = {"reason": "", "detail": "", "at": time.time()}


# -- provider rows -------------------------------------------------------------


def _is_placeholder(value: str) -> bool:
    """A sample key copied from a README (your_typesafe_api_key_here) is not a key."""
    text = value.strip().lower()
    return not text or text.startswith("your_") or text.endswith("_here") or text in ("changeme", "placeholder")


def _has_key(provider: str) -> bool:
    name = KEY_NAMES.get(provider)
    if not name:
        return False
    env = {"typesafe": "TYPESAFE_API_KEY", "drex": "NACE_API_KEY", "openjev": "OPENJEV_API_KEY"}.get(provider, "")
    value = (os.environ.get(env, "") if env else "").strip()
    if value and not _is_placeholder(value):
        return True
    return bool(secrets.get_key(name))


def _local_status(supervisor) -> tuple[str, str]:
    if supervisor is None:
        return "server_stopped", ""
    status = supervisor.status()
    state = status.get("state", "stopped")
    if state == "running":
        return "server_running", status.get("model", "")
    if state == "starting":
        return "server_starting", status.get("model", "")
    if state == "restarting":
        return "server_starting", status.get("model", "")
    if state == "unhealthy":
        return "server_unhealthy", status.get("error", "")
    return "server_stopped", ""


def provider_rows(cfg, supervisor=None) -> list[dict]:
    """One row per decision provider: what it is, whether it can answer, why not."""
    chain = provider_names(cfg)
    rows: list[dict] = []
    for pid in ("typesafe", "drex", "openjev", "kev", "cua-s1", "mock"):
        label, kind, default_model = PROVIDER_LABELS[pid]
        last = LAST.get(pid, {})
        reason = last.get("reason", "")
        row: dict[str, Any] = {
            "id": pid,
            "label": label,
            "kind": kind,
            "model": (cfg.decision_model if pid in ("typesafe", "drex", "openjev") and cfg.decision_model and cfg.decision_model != "kev" else default_model),
            "in_chain": pid in chain,
            "position": chain.index(pid) + 1 if pid in chain else 0,
            "has_key": _has_key(pid) if kind == "api" else True,
            "detail": "",
            "status": "ready",
        }
        if kind == "api":
            if not row["has_key"]:
                row["status"] = "missing_key"
            elif reason == "quota":
                row["status"] = "out_of_credits"
                row["detail"] = last.get("detail", "")
            elif reason == "rate_limit":
                row["status"] = "rate_limited"
                row["detail"] = last.get("detail", "")
            elif reason == "setup":
                detail = last.get("detail", "")
                if "not installed" in detail:
                    row["status"] = "missing_sdk"
                elif "not set" in detail or "API_KEY" in detail:
                    row["status"] = "missing_key"
                else:
                    row["status"] = "unreachable"
                row["detail"] = detail
            elif reason == "transport":
                row["status"] = "unreachable"
                row["detail"] = last.get("detail", "")
        elif kind == "local":
            state, detail = _local_status(supervisor)
            row["status"] = state
            row["detail"] = detail
        else:
            row["status"] = "ready"
        rows.append(row)
    return rows


# -- the chain -----------------------------------------------------------------


def get_chain(cfg) -> list[str]:
    return provider_names(cfg)


def set_chain(cfg, names: Iterable[str]) -> list[str]:
    cleaned: list[str] = []
    for name in names:
        key = str(name or "").strip().lower()
        if not key:
            continue
        if key not in PROVIDERS:
            raise ValueError(f"unknown decision provider {key!r} ({', '.join(PROVIDERS)})")
        if key not in cleaned:
            cleaned.append(key)
    if not cleaned:
        raise ValueError("the chain needs at least one provider")
    cfg.decision_provider = cleaned[0]
    cfg.decision_fallback = ",".join(cleaned[1:])
    return cleaned


# -- Test ----------------------------------------------------------------------


class _Fixed:
    def __init__(self, name: str, scores: ModelScores) -> None:
        self.name = name
        self._scores = scores

    def score(self, request: DecisionRequest) -> ModelScores:
        return self._scores


def test_provider(cfg, provider: str | None = None) -> dict:
    """Send the fixed choice request to one provider and report the answer and latency."""
    name = (provider or (provider_names(cfg) or ["mock"])[0]).strip().lower()
    request = DecisionRequest.from_validated(validate_request(TEST_REQUEST))
    started = time.perf_counter()
    try:
        model = build_provider(name, cfg)
        scores = model.score(request)
    except Exception as error:
        ms = round((time.perf_counter() - started) * 1000)
        reason = classify(error) or "error"
        note_failure(name, reason, str(error))
        return {"ok": False, "provider": name, "reason": reason, "error": str(error)[:300], "ms": ms}
    ms = round((time.perf_counter() - started) * 1000)
    result = choose(_Fixed(name, scores), request)
    if result.kind == "error":
        note_failure(name, "malformed", "the answer did not validate")
        return {"ok": False, "provider": name, "reason": "malformed", "error": "the answer did not validate", "ms": ms}
    note_success(name)
    return {
        "ok": True,
        "provider": name,
        "selected": result.selected_id,
        "confidence": result.confidence,
        "probabilities": dict(result.probabilities),
        "model": result.model,
        "kind": result.kind,
        "ms": ms,
    }


# -- local Kev models ----------------------------------------------------------


def gpu_vram_gb() -> float | None:
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=20,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return round(int(result.stdout.strip().splitlines()[0]) / 1024, 1)
    except Exception:
        return None


def kev_models(supervisor, *, vram_gb: float | None = None, models_dir: str | Path | None = None) -> list[dict]:
    """The local Kev models with a fits-your-GPU badge and download state."""
    if vram_gb is None:
        vram_gb = gpu_vram_gb()
    directory = Path(models_dir) if models_dir else getattr(supervisor, "models_dir", None)
    current = supervisor.status() if supervisor is not None else {"state": "stopped", "model": ""}
    rows: list[dict] = []
    for spec in getattr(supervisor, "models", ()):
        downloaded = True
        if spec.filename and directory is not None:
            downloaded = (Path(directory) / spec.filename).exists()
        rows.append(
            {
                "id": spec.id,
                "label": spec.label,
                "kind": spec.kind,
                "port": spec.port,
                "context": spec.context,
                "min_vram_gb": spec.min_vram_gb,
                "fits": vram_gb is None or spec.min_vram_gb <= vram_gb,
                "downloaded": downloaded,
                "filename": spec.filename,
                "repo": getattr(spec, "repo", ""),
                "repo_file": getattr(spec, "repo_file", ""),
                "running": current.get("state") == "running" and current.get("model") == spec.id,
                "state": current.get("state", "stopped") if current.get("model") == spec.id else "stopped",
            }
        )
    return rows


# -- Hugging Face GGUF search and downloads -------------------------------------


def _hf_api():
    try:
        from huggingface_hub import HfApi
    except ImportError as error:
        raise RuntimeError("Searching models needs huggingface_hub: pip install huggingface_hub") from error
    token = os.environ.get("HF_TOKEN") or secrets.get_key("huggingface")
    return HfApi(token=token) if token else HfApi()


def search_gguf(query: str, limit: int = 20) -> list[dict]:
    """Hugging Face repositories that hold GGUF files, most downloaded first."""
    api = _hf_api()
    rows: list[dict] = []
    for model in api.list_models(search=query, filter="gguf", sort="downloads", limit=limit):
        tags = list(getattr(model, "tags", None) or [])
        rows.append(
            {
                "id": model.id,
                "downloads": int(getattr(model, "downloads", 0) or 0),
                "likes": int(getattr(model, "likes", 0) or 0),
                "gated": bool(getattr(model, "gated", False)),
                "pipeline": getattr(model, "pipeline_tag", "") or "",
                "tags": [t for t in tags if t in ("gguf", "text-generation", "conversational", "vision", "image-text-to-text")],
                "updated": str(getattr(model, "last_modified", "") or ""),
            }
        )
    return rows


def gguf_files(repo_id: str, revision: str = "main") -> list[dict]:
    """The GGUF files in a repository with their size, sha256 and quant label."""
    api = _hf_api()
    info = api.model_info(repo_id, revision=revision, files_metadata=True)
    rows: list[dict] = []
    for sibling in getattr(info, "siblings", None) or []:
        path = getattr(sibling, "rfilename", "")
        if not path.lower().endswith(".gguf"):
            continue
        lfs = getattr(sibling, "lfs", None)
        size = int(getattr(sibling, "size", 0) or (getattr(lfs, "size", 0) if lfs else 0) or 0)
        sha = (getattr(lfs, "sha256", "") if lfs else "") or ""
        lowered = path.lower()
        quant = ""
        for part in ("q8_0", "q6_k", "q5_k_m", "q5_k_s", "q4_k_m", "q4_k_s", "q4_0", "q3_k_m", "iq4_xs", "iq3_m", "q2_k", "bf16", "f16"):
            if part in lowered:
                quant = part.upper()
                break
        rows.append({"path": path, "size_bytes": size, "sha256": sha, "quant": quant})
    rows.sort(key=lambda row: row["size_bytes"])
    return rows


class Download:
    """One running download, for the tab to poll or watch through events."""

    def __init__(self, repo: str, filename: str, dest: Path, total: int = 0) -> None:
        self.repo = repo
        self.filename = filename
        self.dest = dest
        self.done = 0
        self.total = total
        self.state = "starting"  # starting | downloading | verifying | done | error | cancelled
        self.error = ""
        self.cancel = threading.Event()
        self.started = time.time()

    def to_wire(self) -> dict[str, Any]:
        return {
            "repo": self.repo,
            "filename": self.filename,
            "done": self.done,
            "total": self.total,
            "state": self.state,
            "error": self.error,
            "path": str(self.dest),
        }


def download_gguf(
    repo_id: str,
    filename: str,
    dest_dir: str | Path,
    *,
    revision: str = "main",
    sha256: str = "",
    name: str = "",
    on_progress: Callable[[int, int], None] | None = None,
    cancel: threading.Event | None = None,
    timeout: float = 60.0,
) -> Path:
    """Download one GGUF with resume; a sha256 mismatch deletes it and raises.

    ``name`` saves it under that file name in ``dest_dir`` instead of the repository's
    own (a Kev model row wants the name its supervisor looks for).
    """
    destination = Path(dest_dir) / (name or Path(filename).name)
    destination.parent.mkdir(parents=True, exist_ok=True)
    part = destination.with_name(destination.name + ".part")
    existing = part.stat().st_size if part.exists() else 0
    headers = {"User-Agent": "jevdive"}
    if existing:
        headers["Range"] = f"bytes={existing}-"
    token = os.environ.get("HF_TOKEN") or secrets.get_key("huggingface")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    url = f"https://huggingface.co/{repo_id}/resolve/{revision}/{filename}"
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            resumed = response.status == 206 and existing > 0
            length = int(response.headers.get("Content-Length", 0) or 0)
            total = (existing if resumed else 0) + length
            done = existing if resumed else 0
            mode = "ab" if resumed else "wb"
            with open(part, mode) as handle:
                while True:
                    if cancel is not None and cancel.is_set():
                        raise RuntimeError("cancelled")
                    block = response.read(1 << 20)
                    if not block:
                        break
                    handle.write(block)
                    done += len(block)
                    if on_progress is not None:
                        on_progress(done, total)
    except urllib.error.HTTPError as error:
        if error.code == 416 and existing:  # the part file is already the whole file
            total = done = existing
        elif error.code in (401, 403):
            raise RuntimeError(f"Hugging Face refused the download of {repo_id} (HTTP {error.code}); sign in with HF_TOKEN") from None
        elif error.code == 404:
            raise RuntimeError(f"{filename} was not found in {repo_id}") from None
        else:
            raise RuntimeError(f"Hugging Face returned HTTP {error.code} for {repo_id}") from None
    if sha256:
        if on_progress is not None:
            on_progress(done, total)
        digest = hashlib.sha256()
        with open(part, "rb") as handle:
            for block in iter(lambda: handle.read(1 << 20), b""):
                digest.update(block)
        if digest.hexdigest().lower() != sha256.lower():
            part.unlink(missing_ok=True)
            raise ValueError(f"sha256 mismatch for {filename}: the download was bad or truncated and has been deleted")
    part.replace(destination)
    return destination
