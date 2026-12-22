"""What the Magnitude panel in the LLM tab asks the engine for.

The bundled Magnitude engine (magnitude.py) does the work: this module shapes its
catalog, installed models and load plans for the settings screen, and adds the
two API calls the panel needs (load plan, stop instance).
"""

from __future__ import annotations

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


def explore_rows() -> list[dict]:
    """The engine's catalog, biggest estimated decode speed first when it says."""
    rows = [catalog_row(entry) for entry in magnitude.explore()]
    rows.sort(key=lambda row: (-(row["tok_s"] or 0), row["download_bytes"] or 1 << 60, row["name"]))
    return rows


def installed_rows() -> list[dict]:
    """Models installed on this PC, with their size, state and speed if the engine knows it."""
    rows: list[dict] = []
    for entry in magnitude.local_models():
        model_id = str(entry.get("modelId") or "")
        state = entry.get("state")
        tag = state.get("_tag") if isinstance(state, Mapping) else str(state or "")
        rows.append(
            {
                "id": model_id,
                "name": str(entry.get("name") or model_id),
                "description": str(entry.get("description") or "")[:200],
                "state": str(tag or ""),
                "size_bytes": int(entry.get("sizeBytes") or 0),
                "tok_s": _walk_tokens_per_second(entry),
                "loaded": bool(entry.get("loaded") or entry.get("active")),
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
    """Unload the running model (the engine keeps serving, with nothing loaded)."""
    payload = magnitude.health() or {}
    instance = str(payload.get("id") or magnitude.ENGINE_INSTANCE)
    try:
        result = magnitude.api("POST", f"/api/v1/instances/{quote(instance, safe='')}/stop", {}, timeout=30)
    except magnitude.MagnitudeError as error:
        return {"ok": False, "error": str(error)}
    return {"ok": True, "result": result if isinstance(result, Mapping) else {}}


def status(decision_vram_gb: float = 0.0) -> dict:
    """Engine state plus this PC's VRAM and what the local decision model is using."""
    from .decision_tab import gpu_vram_gb

    state = magnitude.status()
    total = gpu_vram_gb() or 0.0
    return {
        "installed": magnitude.engine_exe() is not None,
        "running": state.running,
        "version": state.version,
        "engine": state.engine,
        "active_model": state.active_model,
        "models": state.models,
        "address": state.address,
        "vram_gb": total,
        "decision_vram_gb": decision_vram_gb,
    }
