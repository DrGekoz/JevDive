"""Handy's bundled speech-to-text model catalog (vendored, MIT, credited in NOTICE).

``data/stt_catalog.json`` is Handy's own ``catalog.json`` (schema 2, transcribe.cpp
0.6.0) copied unchanged: 84 models with their Hugging Face repository, pinned
revision, per-quant file names, sizes and sha256 hashes, languages, streaming
capability and benchmark results. The Voice & STT tab reads it here so it can
offer the same models with the same facts and no Handy app installed.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable

DATA = Path(__file__).parent / "data" / "stt_catalog.json"

# Handy's own editorial order (lower is better); ids not listed come after.
RANKING = (
    "parakeet-unified-en-0.6b",
    "nemotron-3.5-asr-streaming-0.6b",
    "canary-180m-flash",
    "cohere-transcribe-03-2026",
    "whisper-medium",
    "Voxtral-Mini-4B-Realtime-2602",
    "parakeet-tdt-0.6b-v3",
    "parakeet-tdt-0.6b-v2",
    "Qwen3-ASR-0.6B",
    "Fun-ASR-MLT-Nano-2512",
)


@lru_cache(maxsize=1)
def catalog() -> dict[str, Any]:
    return json.loads(DATA.read_text(encoding="utf-8"))


def _files(entry: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    files = entry.get("files")
    if isinstance(files, dict):
        for quant, meta in files.items():
            if not isinstance(meta, dict):
                continue
            rows.append(
                {
                    "quant": str(quant),
                    "filename": str(meta.get("filename") or ""),
                    "size": int(meta.get("size") or 0),
                    "sha256": str(meta.get("sha256") or ""),
                }
            )
    rows.sort(key=lambda row: row["size"] or 1 << 60)
    return rows


def _speed(entry: dict[str, Any]) -> dict[str, float]:
    results = catalog().get("results") or {}
    result = results.get(entry.get("id")) if isinstance(results, dict) else None
    perf = result.get("performance") if isinstance(result, dict) else None
    if not isinstance(perf, dict):
        return {}
    return {key: float(value) for key, value in perf.items() if isinstance(value, (int, float)) and value > 0}


def _accuracy(entry: dict[str, Any]) -> dict[str, float]:
    results = catalog().get("results") or {}
    result = results.get(entry.get("id")) if isinstance(results, dict) else None
    accuracy = result.get("accuracy") if isinstance(result, dict) else None
    if not isinstance(accuracy, dict):
        return {}
    out: dict[str, float] = {}
    for language, value in accuracy.items():
        if isinstance(value, dict) and isinstance(value.get("error"), (int, float)):
            out[str(language)] = round(float(value["error"]), 2)
    return out


def row(entry: dict[str, Any]) -> dict[str, Any]:
    """One catalog model, normalised for the tab."""
    capabilities = entry.get("capabilities") if isinstance(entry.get("capabilities"), dict) else {}
    streaming = entry.get("streaming") if isinstance(entry.get("streaming"), dict) else None
    files = _files(entry)
    quant = str(entry.get("quant") or "")
    default = next((f for f in files if f["quant"] == quant), files[0] if files else None)
    languages = entry.get("languages") if isinstance(entry.get("languages"), list) else []
    model_id = str(entry.get("id") or "")
    speed = _speed(entry)
    accuracy = _accuracy(entry)
    rank = RANKING.index(model_id) + 1 if model_id in RANKING else 0
    return {
        "id": model_id,
        "name": str(entry.get("name") or model_id),
        "description": str(entry.get("description") or ""),
        "repository": str(entry.get("repository") or ""),
        "revision": str(entry.get("revision") or ""),
        "family": str(entry.get("family") or ""),
        "parameters": str(entry.get("parameters") or ""),
        "languages": [str(code) for code in languages],
        "quant": quant,
        "curated": bool(entry.get("curated")),
        "role": str(entry.get("role") or ""),
        "license": str(entry.get("license") or ""),
        "streaming": bool(capabilities.get("streaming")) and streaming is not None,
        "streaming_mode": str(streaming.get("mode") or "") if streaming else "",
        "language_detection": bool(capabilities.get("languageDetection")),
        "timestamps": bool(capabilities.get("timestamps")),
        "file": default or {},
        "files": files,
        "speed": speed,
        "accuracy": accuracy,
        "rank": rank,
    }


def rows(*, query: str = "", role: str = "asr", limit: int = 0, curated_first: bool = True) -> list[dict[str, Any]]:
    """The catalog as rows: curated (Handy's picks) first, then its ranking, then speed."""
    needle = (query or "").strip().lower()
    out: list[dict[str, Any]] = []
    for entry in catalog().get("models", []):
        if not isinstance(entry, dict):
            continue
        if role and entry.get("role") and entry.get("role") != role:
            continue
        item = row(entry)
        if needle and needle not in item["id"].lower() and needle not in item["name"].lower() and needle not in item["description"].lower():
            continue
        out.append(item)

    def order(item: dict[str, Any]) -> tuple:
        rank = item["rank"] or 999
        speed = item["speed"].get("accelerated") or item["speed"].get("cpu") or 0
        return (0 if (curated_first and item["curated"]) else 1, rank, -speed, item["file"].get("size", 0) if item["file"] else 0)

    out.sort(key=order)
    return out[:limit] if limit else out


def model(model_id: str) -> dict[str, Any]:
    for entry in catalog().get("models", []):
        if isinstance(entry, dict) and entry.get("id") == model_id:
            return row(entry)
    raise ValueError(f"unknown speech model {model_id!r}")


def file_for(model_id: str, quant: str = "") -> dict[str, Any]:
    """The file to download: the quant asked for, else the model's default quant."""
    item = model(model_id)
    if quant:
        for candidate in item["files"]:
            if candidate["quant"].lower() == quant.lower():
                return candidate
        raise ValueError(f"{model_id} has no {quant} file")
    if not item["file"]:
        raise ValueError(f"{model_id} has no downloadable file in the catalog")
    return item["file"]


def id_for_filename(filename: str) -> str:
    """The catalog id of a file, or "" when the catalog does not know that file."""
    name = filename.replace("\\", "/").split("/")[-1]
    for entry in catalog().get("models", []):
        if not isinstance(entry, dict):
            continue
        for file in _files(entry):
            if file["filename"] == name:
                return str(entry.get("id") or "")
    return ""


def languages_text(item: dict[str, Any]) -> str:
    codes: Iterable[str] = item.get("languages") or []
    return ", ".join(codes)
