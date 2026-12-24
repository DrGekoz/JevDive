"""Magnitude's inference engine, bundled with JevDive.

Magnitude is its own Rust inference stack, not llama-server: it picks the quant that
fits this GPU, pairs each model with a drafter for speculative decoding (MTP, DFlash,
DSpark, DFlash2, LiLiCorr), streams experts from RAM or disk when a model is bigger
than VRAM, and serves an OpenAI-compatible API. JevDive ships it:

* Setup installs ``magnitude-inference`` (Magnitude's ``icn-base`` release artifact,
  pinned by SHA-256) into JevDive's tools folder and writes the ``installation.json``
  declaration next to its ``bin/`` folder.
* :func:`start_engine` runs it as JevDive's own sidecar with JevDive's own model store
  and cache, on JevDive's own port (127.0.0.1:10101, so it never collides with
  Magnitude's desktop app, which takes 10100) unless told otherwise.
* Everything else here talks to the engine's HTTP API: models, the catalog
  (:func:`explore`), adding and downloading a model (:func:`add_model`,
  :func:`start_download`), drafter pairing (:func:`set_drafter`).

Nothing here needs Magnitude's desktop app or its ``magnitude`` CLI.
"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# JevDive's engine has a port of its own: Magnitude's desktop app listens on 10100 when it runs.
SERVICE = "http://127.0.0.1:10101"
BASE_URL = SERVICE + "/v1"  # the bundled engine (icn-base) serves the OpenAI API at /v1; Magnitude's own app uses /inference/v1
ENGINE_COMPONENT = "magnitude-inference"
ENGINE_PORT = 10101
ENGINE_INSTANCE = "jevdive"


class MagnitudeError(RuntimeError):
    """The engine or its API is not available."""


@dataclass(frozen=True)
class MagnitudeStatus:
    running: bool
    version: str
    active_model: str
    address: str
    models: int
    engine: str = ""  # "bundled" = the engine JevDive started, "magnitude-service" = Magnitude's own app


# -- the engine JevDive runs itself ------------------------------------------


def engine_folder() -> Path | None:
    """Where Setup put the engine, when it is installed."""
    try:
        from jevdive.setup import Setup

        setup = Setup()
        binary = setup.binary(setup.component(ENGINE_COMPONENT))
    except Exception:
        return None
    return binary.parent.parent if binary else None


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
    """'bundled' for the engine JevDive starts, 'magnitude-service' for Magnitude's own app."""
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
    lines = (result.stdout or "").strip().splitlines()
    if not lines or not lines[0].startswith('"'):
        return ""
    return lines[0].split('","')[0].strip('"').lower()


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
    """Make sure the Magnitude inference engine answers on <port>: reuse one that does, else start ours.

    A Magnitude inference engine already answering is reused (ours, or a CLI-installed one on the
    same port). Magnitude's own desktop service is not an inference engine under the paths used
    here (its /api/v1/local-models answers with its web page), so it is never adopted.
    """
    payload = health(port)
    kind = engine_kind(payload)
    if kind in ("bundled", "bundled-other"):
        return f"already running ({kind})", None
    if payload is not None:
        raise MagnitudeError(
            f"port {port} is answering as {kind or 'another service'}, not the Magnitude inference engine"
        )
    return "started", start_engine(port, **kwargs)


# -- the engine's HTTP API ----------------------------------------------------


def api(method: str, path: str, body=None, *, port: int = ENGINE_PORT, timeout: float = 60.0):
    """One call to the engine's API; raises MagnitudeError when it cannot be made."""
    url = service_base(port) + path
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(url, data=data, method=method, headers={"content-type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")[:400]
        raise MagnitudeError(f"{method} {path} -> HTTP {e.code}: {detail}") from e
    except Exception as e:
        raise MagnitudeError(f"the Magnitude engine is not answering on port {port}: {e}") from e
    if not raw.strip():
        return None
    try:
        return json.loads(raw)
    except ValueError as e:
        raise MagnitudeError(f"{method} {path} did not return JSON: {raw[:200]}") from e


def service_models(port: int = ENGINE_PORT) -> list[dict]:
    """Models the engine can serve right now (/v1/models)."""
    payload = api("GET", "/v1/models", port=port, timeout=15)
    data = payload.get("data", []) if isinstance(payload, dict) else []
    return [m for m in data if isinstance(m, dict) and m.get("id")]


def default_model(port: int = ENGINE_PORT) -> str | None:
    """The model the engine has loaded, else the first it can serve (for a provider with no model set)."""
    try:
        for item in instances(port):
            lifecycle = item.get("lifecycle")
            if isinstance(lifecycle, Mapping) and lifecycle.get("_tag") == "Ready" and item.get("modelId"):
                return str(item["modelId"])
    except MagnitudeError:
        pass
    try:
        listed = service_models(port)
    except MagnitudeError:
        return None
    return listed[0]["id"] if listed else None


def explore(port: int = ENGINE_PORT) -> list[dict]:
    """The engine's catalog: models it knows how to run here, with size and drafter."""
    payload = api("GET", "/api/v1/explore", port=port, timeout=60)
    rows = payload.get("models", []) if isinstance(payload, dict) else []
    return [m for m in rows if isinstance(m, dict) and m.get("id")]


def local_models(port: int = ENGINE_PORT) -> list[dict]:
    """Models installed on this computer (or added and waiting to download)."""
    payload = api("GET", "/api/v1/local-models", port=port, timeout=60)
    rows = payload.get("models", []) if isinstance(payload, dict) else []
    return [m for m in rows if isinstance(m, dict) and m.get("modelId")]


def downloads(port: int = ENGINE_PORT) -> list[dict]:
    payload = api("GET", "/api/v1/downloads", port=port, timeout=30)
    rows = payload.get("downloads", []) if isinstance(payload, dict) else []
    return [d for d in rows if isinstance(d, dict)]


def download_summary(download: dict) -> str:
    """One line for a download: its state and, while it runs, bytes and speed."""
    state = download.get("state") or {}
    tag = state.get("_tag") or "?"
    done = state.get("completedBytes")
    total = state.get("totalBytes")
    speed = state.get("bytesPerSecond")
    if isinstance(done, int) and isinstance(total, int) and total > 0:
        text = f"{tag} {done * 100 // total}% ({done / 1e9:.2f} of {total / 1e9:.2f} GB"
        if isinstance(speed, (int, float)) and speed > 0:
            text += f" at {speed / 1e6:.1f} MB/s"
        return text + ")"
    return str(tag)


def _drafter_choice(drafter: str) -> dict:
    value = (drafter or "auto").strip().lower()
    if value in ("auto", "recommended"):
        return {"_tag": "Auto"}
    if value in ("none", "off"):
        return {"_tag": "None"}
    raise MagnitudeError("drafter must be 'auto' or 'none' (the engine picks the recommended one)")


def set_drafter(model_id: str, drafter: str = "auto", *, port: int = ENGINE_PORT) -> dict:
    """Pair a model with its recommended drafter (auto) or turn drafting off (none)."""
    config = api("GET", "/api/v1/local-models/configuration", port=port)
    if not isinstance(config, dict):
        raise MagnitudeError("the engine returned no local-models configuration")
    choice = _drafter_choice(drafter)
    drafters = [d for d in config.get("drafters", []) if isinstance(d, dict) and d.get("modelId") != model_id]
    drafters.append({"modelId": model_id, "drafter": choice})
    config["drafters"] = drafters
    return api("PUT", "/api/v1/local-models/configuration", config, port=port)


def add_model(repository: str, path: str, revision: str, *, drafter: str = "auto", port: int = ENGINE_PORT) -> dict:
    """Add a Hugging Face GGUF to the engine's model list (it still needs downloading)."""
    config = api("GET", "/api/v1/local-models/configuration", port=port)
    if not isinstance(config, dict):
        raise MagnitudeError("the engine returned no local-models configuration")
    model_id = f"hf:{repository}/{path}"
    added = [
        a
        for a in config.get("added", [])
        if isinstance(a, dict) and not (a.get("repository") == repository and a.get("path") == path)
    ]
    added.append({"repository": repository, "path": path, "revision": revision})
    drafters = [d for d in config.get("drafters", []) if isinstance(d, dict) and d.get("modelId") != model_id]
    drafters.append({"modelId": model_id, "drafter": _drafter_choice(drafter)})
    config["added"] = added
    config["drafters"] = drafters
    api("PUT", "/api/v1/local-models/configuration", config, port=port)
    return {"modelId": model_id, "repository": repository, "path": path, "revision": revision, "drafter": drafter}


def start_download(model_id: str, *, port: int = ENGINE_PORT) -> dict:
    payload = api("POST", "/api/v1/downloads", {"modelId": model_id}, port=port, timeout=120)
    download = payload.get("download") if isinstance(payload, dict) else None
    if not isinstance(download, dict):
        raise MagnitudeError(f"the engine did not start a download for {model_id}: {json.dumps(payload)[:300]}")
    return download


def catalog_entry(model_id: str, port: int = ENGINE_PORT) -> dict | None:
    """The catalog row for a model id (repository, path, revision, drafter method)."""
    for row in explore(port):
        if row.get("id") == model_id:
            return row
    return None


def pull(model_id: str, *, drafter: str = "auto", port: int = ENGINE_PORT, wait: bool = True, progress=None) -> dict:
    """Add a catalog model to the engine and download it (model + projector + drafter)."""
    entry = catalog_entry(model_id, port)
    if entry is None:
        raise MagnitudeError(f"{model_id} is not in the engine's catalog; see `jevdive magnitude explore`")
    quant = entry.get("quant") or {}
    repository, path, revision = quant.get("repository"), quant.get("path"), quant.get("revision")
    if not (repository and path and revision):
        raise MagnitudeError(f"the catalog entry for {model_id} has no repository/path/revision")
    add_model(repository, path, revision, drafter=drafter, port=port)
    download = start_download(model_id, port=port)
    if not wait:
        return download
    deadline = time.time() + 6 * 3600
    while time.time() < deadline:
        current = [d for d in downloads(port) if d.get("forModel") == model_id]
        if progress and current:
            progress(current[0])
        if not current:
            break
        tag = ((current[0].get("state") or {}).get("_tag") or "").lower()
        if tag in ("failed", "cancelled", "error"):
            raise MagnitudeError(f"the download of {model_id} ended as {tag}")
        time.sleep(2)
    return {"modelId": model_id, "download": download}


# -- status -------------------------------------------------------------------


def assessments(port: int = ENGINE_PORT) -> dict:
    """The engine's assessment of the catalog for this computer: what fits, where, how fast.

    Each entry carries the model's profiles; a ``Fits`` profile holds its placement (device, host
    and disk bytes), the context it is served at, and estimated decode speeds at several contexts.
    """
    payload = api("GET", "/api/v1/model-assessments", port=port, timeout=60)
    if not isinstance(payload, dict):
        raise MagnitudeError("the engine returned no model assessments")
    return payload


def instances(port: int = ENGINE_PORT) -> list[dict]:
    """Models the engine has loaded (or is loading), with their lifecycle state."""
    payload = api("GET", "/api/v1/instances", port=port, timeout=30)
    items = payload.get("instances") if isinstance(payload, dict) else None
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []


def loading_instance(model_id: str, *, port: int = ENGINE_PORT) -> dict | None:
    """The instance of model_id while it is coming up: `{stage, fraction}` from its lifecycle, or None.

    The engine's Loading lifecycle carries a monotonic fraction in [0, 1] and the stage it is in
    (queued, preparing, compiling, optimizing, initializing, loading_weights, finalizing); only
    Ready means the load is complete.
    """
    for item in instances(port):
        if str(item.get("modelId") or "") != model_id:
            continue
        lifecycle = item.get("lifecycle")
        if isinstance(lifecycle, Mapping) and lifecycle.get("_tag") == "Loading":
            return {"stage": str(lifecycle.get("stage") or ""), "fraction": float(lifecycle.get("fraction") or 0.0)}
        return None
    return None


def load_model(model_id: str, *, port: int = ENGINE_PORT, timeout: float = 900.0, progress=None) -> dict:
    """Make the engine load a model now and keep it resident; returns its instance once ready.

    While the load runs, progress({stage, fraction}) is called as the engine reports its lifecycle,
    so the panel can show a chip with a bar and a percentage.
    """
    box: dict = {}

    def call() -> None:
        try:
            box["result"] = api("POST", "/api/v1/instances", {"modelId": model_id}, port=port, timeout=timeout)
        except Exception as error:  # re-raised on the calling thread
            box["error"] = error

    worker = threading.Thread(target=call, daemon=True, name="magnitude-load")
    worker.start()
    last: tuple[str, float] | None = None
    while worker.is_alive():
        if progress is not None:
            try:
                current = loading_instance(model_id, port=port)
            except MagnitudeError:
                current = None
            if current is not None:
                key = (current["stage"], round(current["fraction"], 3))
                if key != last:
                    last = key
                    progress(current)
        worker.join(0.4)
    if "error" in box:
        raise box["error"]
    payload = box.get("result")
    if not isinstance(payload, dict):
        raise MagnitudeError(f"the engine did not load {model_id}")
    return payload


def status(port: int = ENGINE_PORT) -> MagnitudeStatus:
    """Engine state straight from its /health and /v1/models, with no CLI involved."""
    payload = health(port)
    if not payload:
        return MagnitudeStatus(running=False, version="", active_model="", address="", models=0, engine="")
    kind = engine_kind(payload)
    version = str(payload.get("version") or "")
    address = str(payload.get("origin") or f"127.0.0.1:{port}")
    try:
        listed = service_models(port)
    except MagnitudeError:
        listed = []
    active = ""
    try:
        for item in instances(port):
            lifecycle = item.get("lifecycle")
            if isinstance(lifecycle, Mapping) and lifecycle.get("_tag") == "Ready" and item.get("modelId"):
                active = str(item["modelId"])
                break
    except MagnitudeError:
        active = ""
    if not active and kind == "magnitude-service" and listed:
        # Magnitude's own app keeps the loaded model in its model list, not in /api/v1/instances
        active = str(listed[0].get("name") or listed[0]["id"])
    return MagnitudeStatus(running=True, version=version, active_model=active, address=address, models=len(listed), engine=kind)


def describe(state: MagnitudeStatus | None = None) -> str:
    state = state or status()
    if not state.running:
        return f"no Magnitude engine is answering on {SERVICE} (start one with `jevdive magnitude start`)"
    active = state.active_model or "no model loaded"
    engine = f" | engine {state.engine}" if state.engine else ""
    return f"Magnitude engine {state.version or '?'} at {state.address or SERVICE} | active model {active} | {state.models} models{engine}"
