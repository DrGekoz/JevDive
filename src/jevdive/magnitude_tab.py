"""What the Magnitude panel in the LLM tab asks the engine for.

The bundled Magnitude engine (magnitude.py) does the work: this module shapes its
catalog, installed models, assessments and load plans for the settings screen, and
adds the API calls the panel needs (assessments, load, stop).

The engine assesses every catalog model for this computer: which profile fits, where
its weights sit (VRAM, RAM, disk) and its estimated decode speed. That assessment is
the source of the recommendations the panel lists, fastest first.
"""

from __future__ import annotations

import json
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import quote

from . import magnitude


def _walk_tokens_per_second(value: Any) -> float | None:
    """Find an estimatedTokensPerSecond anywhere in an API object."""
    if isinstance(value, Mapping):
        speed = value.get("estimatedTokensPerSecond")
        if isinstance(speed, (int, float)) and speed > 0:
            return float(speed)
        for item in value.values():
            found = _walk_tokens_per_second(item)
            if found is not None:
                return found
    elif isinstance(value, list):
        for item in value:
            found = _walk_tokens_per_second(item)
            if found is not None:
                return found
    return None


def _params_b(value: Any) -> float | None:
    if not isinstance(value, Mapping):
        return None
    total = value.get("totalParameters")
    if not isinstance(total, (int, float)) or total <= 0:
        return None
    return round(total / 1e9, 1)


def catalog_row(entry: Mapping[str, Any]) -> dict:
    """One explore() row, flattened for the panel."""
    quant_raw = entry.get("quant")
    quant = quant_raw if isinstance(quant_raw, Mapping) else {}
    params_raw = entry.get("parameterization")
    params = params_raw if isinstance(params_raw, Mapping) else {}
    active = params.get("activeParameters")
    drafter = drafter_method(entry)
    return {
        "id": str(entry.get("id") or ""),
        "name": str(entry.get("displayName") or entry.get("id") or ""),
        "variant": str(entry.get("variantLabel") or ""),
        "description": str(entry.get("description") or "")[:300],
        "params_b": _params_b(params),
        "active_params_b": round(active / 1e9, 1) if isinstance(active, (int, float)) and active > 0 else None,
        "architecture": str(params.get("architecture") or ""),
        "quant": str(quant.get("name") or ""),
        "download_bytes": int(quant.get("downloadBytes") or 0),
        "repository": str(quant.get("repository") or ""),
        "license": str(entry.get("license") or ""),
        "tok_s": _walk_tokens_per_second(entry),
        "has_drafter": bool(drafter),
        "drafter": drafter,
    }


def _tag(value: Any) -> str:
    """The _tag of a tagged API value, or the value itself when it is a plain string."""
    if isinstance(value, Mapping):
        return str(value.get("_tag") or "")
    return str(value or "")


def drafter_method(entry: Mapping[str, Any]) -> str:
    """The speculative-decoding method the engine pairs with this catalog model, lowercased.

    The engine's explore row carries it as ``drafter.method._tag`` - ``DFlash``, ``DFlash2``,
    ``Mtp``, ``DSpark`` or ``LiLiCorr`` - beside the Hugging Face reference that downloads it.
    A row whose ``drafter`` is null has nothing to pair with, and never reaches the LLM tab:
    some of those still name a method under ``desired.speculativeMethod``, but that is the
    engine's preference for the model, not a drafter it can fetch.
    """
    drafter = entry.get("drafter")
    if not isinstance(drafter, Mapping):
        return ""
    method = drafter.get("method")
    tag = _tag(method) if isinstance(method, Mapping) else str(method or "")
    return tag.strip().lower()


def _placement(profile: Mapping[str, Any]) -> dict:
    """Where a model's weights sit while it runs: VRAM, RAM and disk bytes."""
    raw = profile.get("placement")
    placed = raw if isinstance(raw, Mapping) else {}
    return {
        "device_bytes": int(placed.get("deviceBytes") or 0),
        "host_bytes": int(placed.get("hostBytes") or 0),
        "disk_bytes": int(placed.get("diskBytes") or 0),
    }


def _assessment(entry: Mapping[str, Any]) -> dict | None:
    """Flatten one assessment snapshot entry: does it fit, how fast, at what context, placed where."""
    state = entry.get("state")
    if not isinstance(state, Mapping) or _tag(state.get("_tag")) != "Assessed":
        return None
    profiles = [p for p in (state.get("profiles") or []) if isinstance(p, Mapping)]
    if not profiles:
        return None
    fits = next((p for p in profiles if _tag(p.get("_tag")) == "Fits"), None)
    profile = fits or profiles[0]
    residency_raw = profile.get("residency")
    residency = residency_raw if isinstance(residency_raw, Mapping) else {}
    performance = residency.get("performance")
    samples = [
        s
        for s in ((performance.get("samples") if isinstance(performance, Mapping) else None) or [])
        if isinstance(s, Mapping) and isinstance(s.get("estimatedTokensPerSecond"), (int, float))
    ]
    served = profile.get("served")
    served_map = served if isinstance(served, Mapping) else {}
    breakdown = profile.get("memoryBreakdown")
    breakdown_map = breakdown if isinstance(breakdown, Mapping) else {}
    caps_raw = state.get("capabilities")
    caps = caps_raw if isinstance(caps_raw, Mapping) else {}
    reasoning_raw = caps.get("reasoning")
    reasoning = reasoning_raw if isinstance(reasoning_raw, Mapping) else {}
    placement = _placement(profile)
    fastest = max((float(s["estimatedTokensPerSecond"]) for s in samples), default=None)
    return {
        "assessed": True,
        "fits": fits is not None,
        "tok_s": round(float(samples[0]["estimatedTokensPerSecond"]), 1) if samples else None,
        "peak_tok_s": round(fastest, 1) if fastest else None,
        "context_tokens": int(served_map.get("contextLength") or 0),
        "device_bytes": placement["device_bytes"],
        "host_bytes": placement["host_bytes"],
        "disk_bytes": placement["disk_bytes"],
        "weights_bytes": int(breakdown_map.get("weightsBytes") or 0),
        "residency": _tag(residency.get("_tag")),
        "reasoning": bool(reasoning.get("supported")),
        "vision": bool(caps.get("vision")),
        "tools": bool(caps.get("tools")),
    }


def assessments_by_id(snapshot: Mapping[str, Any] | None = None) -> dict[str, dict]:
    """The engine's assessment of every catalog model, keyed by model id."""
    payload = snapshot if snapshot is not None else magnitude.assessments()
    models = payload.get("models") if isinstance(payload, Mapping) else None
    entries = models.get("entries") if isinstance(models, Mapping) else None
    result: dict[str, dict] = {}
    for entry in entries or []:
        if not isinstance(entry, Mapping):
            continue
        subject = entry.get("subject")
        model_id = str((subject or {}).get("modelId") or "") if isinstance(subject, Mapping) else ""
        assessed = _assessment(entry)
        if model_id and assessed is not None:
            result[model_id] = assessed
    return result


def _installed_ids() -> set[str]:
    try:
        return {str(m.get("modelId") or "") for m in magnitude.local_models() if isinstance(m, Mapping)}
    except magnitude.MagnitudeError:
        return set()


def catalog() -> list[dict]:
    """Every catalog model with its assessment for this PC: fits, speed, context, placement, installed."""
    assessed = assessments_by_id()
    installed = _installed_ids()
    rows: list[dict] = []
    seen: set[str] = set()
    for entry in magnitude.explore():
        row = catalog_row(entry)
        seen.add(row["id"])
        found = assessed.get(row["id"], {})
        rows.append({**row, **found, "assessed": bool(found), "installed": row["id"] in installed})
    for model_id, found in assessed.items():
        if model_id not in seen:
            rows.append({"id": model_id, "name": model_id, "variant": "", "description": "", "params_b": None,
                         "active_params_b": None, "architecture": "", "quant": "", "download_bytes": 0,
                         "repository": "", "license": "", "tok_s": None, "has_drafter": False,
                         "drafter": "", **found, "assessed": True, "installed": model_id in installed})
    return rows


def vision_only(rows: list[dict]) -> list[dict]:
    """The rows whose model reads images: the LLM tab plans from pictures, so it offers only these."""
    return [row for row in rows if row.get("vision")]


def drafter_only(rows: list[dict]) -> list[dict]:
    """The rows the engine pairs with a drafter: without one there is no speculative decoding."""
    return [row for row in rows if row.get("has_drafter")]


def view(rows: list[dict], vision: bool = False) -> dict:
    """The recommendation payload for one view of a catalog scan: what fits, fastest first.

    `vision` is the LLM tab's view: it keeps only models that read images AND pair with a
    drafter, because that page lists what it can actually plan with, at speed.
    """
    fitting = [row for row in rows if row.get("fits")]
    if vision:
        fitting = drafter_only(vision_only(fitting))
    fitting.sort(key=lambda row: (-(row.get("tok_s") or 0), row.get("download_bytes") or 0, row["name"]))
    others = sum(1 for row in rows if row.get("assessed") and not row.get("fits"))
    return {"recommended": fitting, "does_not_fit": others}


def recommendations(vision: bool = False) -> dict:
    """The models Magnitude says fit this computer, best estimated decode speed first.

    This is the live scan: it asks the engine to assess the whole catalog. The panel goes
    through `recommend()` instead, which answers from the snapshot on disk and scans in the
    background. `vision` keeps only the models that read images AND pair with a drafter.
    """
    return view(catalog(), vision)


def explore_rows(vision: bool = False) -> list[dict]:
    """The engine's catalog, biggest estimated decode speed first when it says.

    `vision` keeps only the models that read images, for the LLM tab.
    """
    rows = [catalog_row(entry) for entry in magnitude.explore()]
    if vision:  # a raw catalog row carries no assessment, and the assessment is where `vision` lives
        rows = drafter_only(vision_only([{**row, **assessments_by_id().get(row["id"], {})} for row in rows]))
    rows.sort(key=lambda row: (-(row["tok_s"] or 0), row["download_bytes"] or 1 << 60, row["name"]))
    return rows


# -- instant answers: a snapshot on disk, refreshed in the background ----------------

CACHE_NAME = "magnitude-recommendations.json"
CACHE_STALE_SECONDS = 900.0

# Catalog rows for a few small vision models that pair with a drafter, so the very first call
# after an install - with no snapshot on disk yet - answers in milliseconds instead of waiting
# for a full assessment of the catalog. Every value here is the engine's own catalog data
# (quant.downloadBytes, parameterization.totalParameters, quant.name, license); nothing claims
# a speed, a context or a fit, because nothing has been assessed. The refresh that follows
# replaces these rows with the engine's answer for this PC.
SEEDS: tuple[dict, ...] = (
    {"id": "hf:unsloth/Qwen3.5-4B-MTP-GGUF/Qwen3.5-4B-UD-Q4_K_XL.gguf", "name": "Qwen3.5 4B", "variant": "Q4",
     "params_b": 4.0, "quant": "UD-Q4_K_XL", "download_bytes": 3666233216, "repository": "unsloth/Qwen3.5-4B-MTP-GGUF",
     "license": "apache-2.0", "drafter": "dflash"},
    {"id": "hf:nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B-4GB/Nemotron-3.5-Bolt-E4B-Q4_K_M.gguf", "name": "Nemotron 3.5 Bolt E4B",
     "variant": "Q4", "params_b": 7.5, "quant": "Q4_K_M", "download_bytes": 7171998464,
     "repository": "nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B-4GB", "license": "openmdw-1.1", "drafter": "dflash"},
    {"id": "hf:unsloth/gemma-4-12B-it-qat-GGUF/gemma-4-12B-it-qat-UD-Q4_K_XL.gguf", "name": "Gemma 4 12B", "variant": "Q4 QAT",
     "params_b": 11.9, "quant": "UD-Q4_K_XL", "download_bytes": 6891472640, "repository": "unsloth/gemma-4-12B-it-qat-GGUF",
     "license": "apache-2.0", "drafter": "mtp"},
    {"id": "hf:unsloth/Qwen3.6-35B-A3B-MTP-GGUF/Qwen3.6-35B-A3B-UD-Q4_K_XL.gguf", "name": "Qwen3.6 35B-A3B", "variant": "Q4",
     "params_b": 35.0, "quant": "UD-Q4_K_XL", "download_bytes": 23756485536, "repository": "unsloth/Qwen3.6-35B-A3B-MTP-GGUF",
     "license": "apache-2.0", "drafter": "dflash"},
    {"id": "hf:ISTA-DASLab/Inkling-2-Mini-GSQ-RCO-GGUF/Inkling-2-Mini-GSQ-RCO-Q2_K_XL.gguf", "name": "Inkling 2 Mini",
     "variant": "Q2", "params_b": 26.4, "quant": "Q2_K_XL", "download_bytes": 10434322400,
     "repository": "ISTA-DASLab/Inkling-2-Mini-GSQ-RCO-GGUF", "license": "apache-2.0", "drafter": "dflash2"},
)

_refresh_lock = threading.Lock()
_refresh_thread: threading.Thread | None = None


def cache_path() -> Path:
    """Where the last assessment snapshot is kept: JevDive's own cache folder, beside the data root."""
    from .setup import data_dir

    return data_dir() / "cache" / CACHE_NAME


def cached_snapshot() -> dict:
    """The snapshot the last refresh wrote: {version, saved_at, views: {all, vision}}."""
    try:
        payload = json.loads(cache_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(payload, dict) or payload.get("version") != 1:
        return {}
    return payload


def _save_snapshot(views: dict, saved_at: float) -> None:
    """Write the snapshot atomically; a cache folder that cannot be written costs no answer."""
    path = cache_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_name(path.name + ".new")
        partial.write_text(json.dumps({"version": 1, "saved_at": saved_at, "views": views}), encoding="utf-8")
        partial.replace(path)
    except OSError:
        return


def _seed_rows(vision: bool) -> list[dict]:
    """The static first answer, in the shape a catalog row has (nothing assessed yet)."""
    rows = [
        {
            "id": seed["id"],
            "name": seed["name"],
            "variant": seed["variant"],
            "description": "",
            "params_b": seed["params_b"],
            "active_params_b": None,
            "architecture": "",
            "quant": seed["quant"],
            "download_bytes": seed["download_bytes"],
            "repository": seed["repository"],
            "license": seed["license"],
            "tok_s": None,
            "has_drafter": True,
            "drafter": seed["drafter"],
            "assessed": False,
            "fits": None,
            "vision": True,
            "installed": False,
            "cached": True,
            "seed": True,
        }
        for seed in SEEDS
    ]
    return vision_only(rows) if vision else rows


def _refresh(emit) -> None:
    """Scan the whole catalog for this PC, keep the result on disk, then let the page redraw."""
    global _refresh_thread
    views: dict | None = None
    saved_at = 0.0
    try:
        rows = catalog()
        saved_at = time.time()
        views = {"all": view(rows, False), "vision": view(rows, True)}
        _save_snapshot(views, saved_at)
    except magnitude.MagnitudeError:
        pass  # the engine is not answering: keep serving the snapshot we have
    finally:
        with _refresh_lock:
            _refresh_thread = None
    if emit and views is not None:
        emit({
            "type": "magnitude",
            "state": "assessed",
            "saved_at": round(saved_at, 3),
            "count": len(views["vision"]["recommended"]),
            "text": f"Assessed this PC: {len(views['vision']['recommended'])} vision models pair with a drafter",
        })


def _start_refresh(emit) -> bool:
    """Run one background scan unless one is already running. True when this call started it."""
    global _refresh_thread
    with _refresh_lock:
        if _refresh_thread is not None and _refresh_thread.is_alive():
            return False
        _refresh_thread = threading.Thread(target=_refresh, args=(emit,), daemon=True, name="magnitude-assess")
        _refresh_thread.start()
        return True


def recommend(vision: bool = False, *, emit=None, stale_after: float = CACHE_STALE_SECONDS) -> dict:
    """The recommendations for this PC, answered at once and refreshed behind the answer.

    Stale-while-revalidate: the snapshot on disk is returned immediately (``cached`` true,
    ``scanning`` says whether a fresh scan is now running) and the scan writes the new snapshot
    and pushes a ``magnitude`` ``assessed`` event, so the page redraws when fresh data lands.
    With no snapshot yet, the static seed rows answer in milliseconds and the same scan follows.
    """
    key = "vision" if vision else "all"
    snapshot = cached_snapshot()
    views = snapshot.get("views")
    found = views.get(key) if isinstance(views, dict) else None
    saved_at = float(snapshot.get("saved_at") or 0.0)
    if isinstance(found, dict) and found.get("recommended"):
        result = {
            "recommended": list(found["recommended"]),
            "does_not_fit": int(found.get("does_not_fit") or 0),
            "cached": True,
            "seed": False,
            "saved_at": saved_at,
        }
        scanning = _start_refresh(emit) if time.time() - saved_at > stale_after else False
    else:
        result = {"recommended": _seed_rows(vision), "does_not_fit": 0, "cached": True, "seed": True, "saved_at": saved_at}
        scanning = _start_refresh(emit)
    result["scanning"] = scanning
    return result


def _ready_instances() -> dict[str, str]:
    """model id -> instance id for every model the engine currently has loaded and ready."""
    try:
        items = magnitude.instances()
    except magnitude.MagnitudeError:
        return {}
    ready: dict[str, str] = {}
    for item in items:
        if not isinstance(item, Mapping):
            continue
        lifecycle = item.get("lifecycle")
        if _tag(lifecycle.get("_tag") if isinstance(lifecycle, Mapping) else "") == "Ready":
            model_id = str(item.get("modelId") or "")
            if model_id:
                ready[model_id] = str(item.get("id") or "")
    return ready


def installed_rows() -> list[dict]:
    """Models installed on this PC, with their size, state, speed, placement and whether loaded."""
    try:
        assessed = assessments_by_id()
    except magnitude.MagnitudeError:
        assessed = {}
    ready = _ready_instances()
    rows: list[dict] = []
    for entry in magnitude.local_models():
        model_id = str(entry.get("modelId") or "")
        state = entry.get("state")
        tag = state.get("_tag") if isinstance(state, Mapping) else str(state or "")
        found = assessed.get(model_id, {})
        rows.append(
            {
                "id": model_id,
                "name": str(entry.get("displayName") or entry.get("name") or model_id),
                "variant": str(entry.get("variantLabel") or ""),
                "description": str(entry.get("description") or "")[:200],
                "state": str(tag or ""),
                "size_bytes": int(entry.get("sizeBytes") or 0),
                "tok_s": found.get("tok_s") or _walk_tokens_per_second(entry),
                "scale_tok_s": found.get("peak_tok_s"),
                "context_tokens": found.get("context_tokens") or 0,
                "device_bytes": found.get("device_bytes") or 0,
                "host_bytes": found.get("host_bytes") or 0,
                "disk_bytes": found.get("disk_bytes") or 0,
                "residency": found.get("residency") or "",
                "fits": found.get("fits"),
                "reasoning": found.get("reasoning"),
                "loaded": model_id in ready,
                "instance": ready.get(model_id, ""),
            }
        )
    return rows


def load_plan(model_id: str) -> dict:
    """The engine's plan for a model: memory it needs and where it would run."""
    try:
        payload = magnitude.api("POST", f"/api/v1/models/{quote(model_id, safe='')}/load-plan", {}, timeout=60)
    except magnitude.MagnitudeError as error:
        return {"ok": False, "error": str(error)}
    if not isinstance(payload, Mapping):
        return {"ok": False, "error": "the engine returned no plan"}
    device_raw = payload.get("device")
    device = device_raw if isinstance(device_raw, Mapping) else {}
    return {
        "ok": True,
        "required_bytes": int(payload.get("requiredMemoryBytes") or 0),
        "context_tokens": int(payload.get("contextWindowTokens") or 0),
        "device": str(device.get("_tag") or device.get("name") or ""),
    }


def stop_instance() -> dict:
    """Unload every model the engine has loaded (the engine keeps serving, with nothing loaded)."""
    try:
        items = magnitude.instances()
    except magnitude.MagnitudeError as error:
        return {"ok": False, "error": str(error), "stopped": []}
    stopped: list[str] = []
    errors: list[str] = []
    for item in items:
        if not isinstance(item, Mapping):
            continue
        instance_id = str(item.get("id") or "")
        lifecycle = item.get("lifecycle")
        tag = _tag(lifecycle.get("_tag") if isinstance(lifecycle, Mapping) else "")
        if not instance_id or tag == "Stopped":
            continue
        try:
            magnitude.api("POST", f"/api/v1/instances/{quote(instance_id, safe='')}/stop", {}, timeout=30)
            stopped.append(instance_id)
        except magnitude.MagnitudeError as error:
            errors.append(str(error))
    result: dict = {"ok": not errors, "stopped": stopped}
    if errors:
        result["error"] = "; ".join(errors)
    return result


def free_vram_gb() -> float | None:
    """Free VRAM right now, measured, or None when there is no NVIDIA GPU to ask."""
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=20,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return round(int(result.stdout.strip().splitlines()[0]) / 1024, 1)
    except Exception:
        return None


def status(decision_vram_gb: float = 0.0) -> dict:
    """Engine state plus this PC's VRAM and what the local decision model is using."""
    from .decision_tab import gpu_vram_gb

    state = magnitude.status()
    ready = _ready_instances()
    loaded_id = next(iter(ready), "")
    name = loaded_id
    if loaded_id:
        try:
            name = next(
                (str(m.get("displayName") or "") for m in magnitude.local_models() if str(m.get("modelId") or "") == loaded_id),
                loaded_id,
            )
        except magnitude.MagnitudeError:
            name = loaded_id
    total = gpu_vram_gb() or 0.0
    installed = len(_installed_ids())
    return {
        "installed": magnitude.engine_exe() is not None,
        "running": state.running,
        "version": state.version,
        "engine": state.engine,
        "active_model": name or "",
        "loaded_id": loaded_id,
        "models": installed if state.running else 0,
        "address": state.address,
        "vram_gb": total,
        "free_vram_gb": free_vram_gb(),
        "decision_vram_gb": decision_vram_gb,
    }
