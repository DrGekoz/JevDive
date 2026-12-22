"""Hugging Face search for transcribe.cpp speech models, with a compatibility check.

A GGUF file says what it is in its header: ``general.architecture`` (whisper,
parakeet, canary ...). The header sits in the first few kilobytes, so JevDive
reads it with one HTTP range request and flags a file before anything is
downloaded: only an architecture transcribe.cpp loads (the families in Handy's
catalog, minus the speaker, VAD and diarisation-only models) is offered, and
anything else is refused.
"""

from __future__ import annotations

import json
import os
import struct
import urllib.error
import urllib.parse
import urllib.request
from functools import lru_cache
from typing import Any

from jevdive import stt_catalog

API = "https://huggingface.co/api"
UA = {"User-Agent": "jevdive"}
HEADER_BYTES = 128 * 1024  # the whole KV block of a speech GGUF is a few kilobytes

# Catalog families that are not speech-to-text models: speaker embeddings, VAD,
# a turn detector and a diarisation model.
NOT_TRANSCRIBERS = frozenset({"ecapa_tdnn", "silero_vad", "smart_turn", "sortformer", "nemotron3_diar"})

# transcribe.cpp's GGUF general.architecture is the catalog family name (whisper,
# parakeet, qwen3_asr ...). No aliases: an LLM's "qwen3" or "llama" must not match.
ARCH_ALIASES: dict[str, str] = {}

_SCALARS = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}


@lru_cache(maxsize=1)
def supported() -> frozenset[str]:
    """The general.architecture values transcribe.cpp loads."""
    families = {str(entry.get("family") or "") for entry in stt_catalog.catalog().get("models", [])}
    return frozenset(family for family in families if family and family not in NOT_TRANSCRIBERS)


def _token() -> str:
    try:
        from jevdive import secrets

        return os.environ.get("HF_TOKEN") or secrets.get_key("huggingface") or ""
    except Exception:
        return os.environ.get("HF_TOKEN") or ""


def _get(url: str, *, start: int = 0, end: int | None = None, timeout: float = 30.0) -> bytes:
    headers = dict(UA)
    if end is not None:
        headers["Range"] = f"bytes={start}-{end}"
    token = _token()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def _get_json(url: str, timeout: float = 30.0) -> Any:
    return json.loads(_get(url, timeout=timeout).decode("utf-8"))


def _read_string(data: bytes, at: int) -> tuple[str, int]:
    (length,) = struct.unpack_from("<Q", data, at)
    at += 8
    return data[at : at + length].decode("utf-8", "replace"), at + length


def _skip_value(data: bytes, at: int, kind: int) -> tuple[Any, int]:
    """Read (or skip) one GGUF metadata value; returns it and the offset after it."""
    if kind == 8:
        return _read_string(data, at)
    if kind in _SCALARS:
        size = _SCALARS[kind]
        raw = data[at : at + size]
        at += size
        if kind == 0:
            return bool(raw[0]), at
        if kind in (4, 5, 6, 7, 10, 11, 12):
            fmt = {4: "<I", 5: "<i", 6: "<f", 7: "<?", 10: "<q", 11: "<Q", 12: "<d"}[kind]
            return struct.unpack(fmt, raw)[0], at
        return None, at  # 1, 2, 3: int8/uint16/int16 (never used for the keys we read)
    if kind == 9:  # array
        (item_kind,) = struct.unpack_from("<I", data, at)
        (count,) = struct.unpack_from("<Q", data, at + 4)
        at += 12
        if item_kind == 8:
            for _ in range(count):
                _, at = _read_string(data, at)
            return None, at
        if item_kind in _SCALARS:
            return None, at + _SCALARS[item_kind] * count
        raise ValueError(f"unknown GGUF array type {item_kind}")
    raise ValueError(f"unknown GGUF value type {kind}")


def header_info(data: bytes) -> dict[str, Any]:
    """What a GGUF header says about itself. An empty dict when the bytes are not a GGUF."""
    if len(data) < 24 or data[:4] != b"GGUF":
        return {}
    version = struct.unpack_from("<I", data, 4)[0]
    tensor_count, kv_count = struct.unpack_from("<QQ", data, 8)
    info: dict[str, Any] = {"version": version, "tensors": tensor_count, "keys": kv_count}
    at = 24
    wanted = {"general.architecture": "architecture", "general.name": "name", "stt.capability.streaming": "streaming"}
    try:
        for _ in range(kv_count):
            key, at = _read_string(data, at)
            (kind,) = struct.unpack_from("<I", data, at)
            at += 4
            value, at = _skip_value(data, at, kind)
            if key in wanted and value is not None:
                info[wanted[key]] = value
            if at >= len(data):
                break
    except (struct.error, ValueError):
        pass  # a truncated header still tells us what it managed to read
    return info


def check(architecture: str) -> dict[str, Any]:
    """Is this GGUF architecture one transcribe.cpp loads?"""
    arch = (architecture or "").strip().lower()
    if not arch:
        return {"compatible": False, "reason": "the GGUF header names no architecture"}
    known = supported()
    if arch in known or ARCH_ALIASES.get(arch) in known:
        return {"compatible": True, "reason": ""}
    return {"compatible": False, "reason": f"transcribe.cpp does not load '{arch}' models"}


def search(query: str, limit: int = 15) -> list[dict[str, Any]]:
    """Hugging Face repositories that hold GGUF speech models, most downloaded first."""
    params = {
        "search": query,
        "filter": "gguf",
        "pipeline_tag": "automatic-speech-recognition",
        "sort": "downloads",
        "direction": "-1",
        "limit": str(max(1, int(limit))),
    }
    url = f"{API}/models?{urllib.parse.urlencode(params)}"
    rows: list[dict[str, Any]] = []
    for entry in _get_json(url) or []:
        rows.append(
            {
                "id": str(entry.get("id") or ""),
                "downloads": int(entry.get("downloads") or 0),
                "likes": int(entry.get("likes") or 0),
                "gated": bool(entry.get("gated", False)),
                "pipeline": str(entry.get("pipeline_tag") or ""),
                "tags": [tag for tag in (entry.get("tags") or []) if tag in ("gguf", "automatic-speech-recognition")],
                "updated": str(entry.get("lastModified") or ""),
            }
        )
    return [row for row in rows if row["id"]]


def probe(repo: str, path: str, revision: str = "main", timeout: float = 20.0) -> dict[str, Any]:
    """Read a GGUF file's header over HTTP and say whether transcribe.cpp can load it."""
    url = f"https://huggingface.co/{repo}/resolve/{revision}/{urllib.parse.quote(path)}"
    try:
        info = header_info(_get(url, end=HEADER_BYTES - 1, timeout=timeout))
    except (urllib.error.URLError, OSError, ValueError) as error:
        return {"architecture": "", "compatible": False, "reason": f"the header could not be read: {error}"[:200], "streaming": None}
    verdict = check(str(info.get("architecture") or ""))
    return {
        "architecture": str(info.get("architecture") or ""),
        "compatible": verdict["compatible"],
        "reason": verdict["reason"],
        "streaming": bool(info["streaming"]) if "streaming" in info else None,
    }


def _quant(path: str) -> str:
    lowered = path.lower()
    for part in ("q8_0", "q6_k", "q5_k_m", "q5_k_s", "q4_k_m", "q4_k_s", "q4_0", "q3_k_m", "iq4_xs", "iq3_m", "q2_k", "bf16", "f16"):
        if part in lowered:
            return part.upper()
    return ""


def files(repo: str, revision: str = "main", probe_headers: bool = True) -> list[dict[str, Any]]:
    """The GGUF files in a repository, each flagged with what its header says."""
    url = f"{API}/models/{repo}/tree/{revision}?recursive=true"
    rows: list[dict[str, Any]] = []
    for entry in _get_json(url) or []:
        path = str(entry.get("path") or "")
        if entry.get("type") != "file" or not path.lower().endswith(".gguf"):
            continue
        lfs = entry.get("lfs") or {}
        row: dict[str, Any] = {
            "path": path,
            "size_bytes": int(lfs.get("size") or entry.get("size") or 0),
            "sha256": str(lfs.get("oid") or lfs.get("sha256") or ""),
            "quant": _quant(path),
            "architecture": "",
            "compatible": False,
            "reason": "",
            "streaming": None,
        }
        if probe_headers:
            row.update(probe(repo, path, revision))
        rows.append(row)
    rows.sort(key=lambda row: (not row["compatible"], row["size_bytes"]))
    return rows
