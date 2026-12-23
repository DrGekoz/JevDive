"""What the Magnitude panel in the LLM tab asks the engine for.

The bundled Magnitude engine (magnitude.py) does the work: this module shapes its
catalog, installed models, assessments and load plans for the settings screen, and
adds the API calls the panel needs (assessments, load, stop).

The engine assesses every catalog model for this computer: which profile fits, where
its weights sit (VRAM, RAM, disk) and its estimated decode speed. That assessment is
the source of the recommendations the panel lists, fastest first.
"""

from __future__ import annotations

import subprocess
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
    }


def _tag(value: Any) -> str:
    """The _tag of a tagged API value, or the value itself when it is a plain string."""
    if isinstance(value, Mapping):
        return str(value.get("_tag") or "")
    return str(value or "")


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
                         "repository": "", "license": "", "tok_s": None, **found, "assessed": True,
                         "installed": model_id in installed})
    return rows


def vision_only(rows: list[dict]) -> list[dict]:
    """The rows whose model reads images: the LLM tab plans from pictures, so it offers only these."""
    return [row for row in rows if row.get("vision")]


def recommendations(vision: bool = False) -> dict:
    """The models Magnitude says fit this computer, best estimated decode speed first.

    `vision` keeps only the models that read images, for the LLM tab.
    """
    rows = catalog()
    fitting = [row for row in rows if row.get("fits")]
    if vision:
        fitting = vision_only(fitting)
    fitting.sort(key=lambda row: (-(row.get("tok_s") or 0), row.get("download_bytes") or 0, row["name"]))
    others = sum(1 for row in rows if row.get("assessed") and not row.get("fits"))
    return {"recommended": fitting, "does_not_fit": others}


def explore_rows(vision: bool = False) -> list[dict]:
    """The engine's catalog, biggest estimated decode speed first when it says.

    `vision` keeps only the models that read images, for the LLM tab.
    """
    rows = [catalog_row(entry) for entry in magnitude.explore()]
    if vision:  # a raw catalog row carries no assessment, and the assessment is where `vision` lives
        rows = vision_only([{**row, **assessments_by_id().get(row["id"], {})} for row in rows])
    rows.sort(key=lambda row: (-(row["tok_s"] or 0), row["download_bytes"] or 1 << 60, row["name"]))
    return rows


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
