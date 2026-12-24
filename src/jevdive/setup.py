"""JevDive's managed environment: a private Python venv plus pinned, checksum-verified binaries.

Everything lives under one folder (``JEVDIVE_DATA``, by default ``%LOCALAPPDATA%\\JevDiveData``
on Windows - outside the installer folder, which Squirrel wipes on every setup) so a fresh machine can reach a working state from Setup in Settings without
touching the system Python or PATH. Downloads resume from a ``.part`` file and are only
unpacked once their SHA-256 matches the pin below.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import shutil
import subprocess
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

from jevdive import __version__

CHUNK = 1 << 18  # 256 KiB
TIMEOUT_SECONDS = 60
ATTEMPTS = 3
USER_AGENT = "JevDive"

Progress = Callable[..., None]  # keyword: state, done, total, text


LEGACY_ENTRIES = (
    "setup.json",
    "tools",
    "venv",
    "cache",
    "downloads",
    "models",
    "magnitude",
    "python",
    "packages",
)


def migrate_legacy(legacy: Path, root: Path) -> list[str]:
    """Move app data an older version kept inside the installer's folder into ``root``.

    Squirrel's JevDiveSetup.exe deletes the whole folder it installs into ("burning it to the
    ground") before copying a new version in. The data root used to be that same folder
    (``%LOCALAPPDATA%\\JevDive``), so every manual installer run took the venv, every tool and
    every downloaded model with it. The Windows data root is ``%LOCALAPPDATA%\\JevDiveData`` now,
    a sibling the installer never touches; whatever still sits in the old folder is moved across
    once, and an old folder that is already empty or has no setup.json is left alone.
    """
    moved: list[str] = []
    try:
        legacy, root = Path(legacy), Path(root)
        if legacy == root or not legacy.is_dir():
            return moved
        if (root / "setup.json").is_file():
            return moved  # this root is already in use: leave the old folder alone
        for name in LEGACY_ENTRIES:
            source = legacy / name
            target = root / name
            if not source.exists() or target.exists():
                continue
            try:
                root.mkdir(parents=True, exist_ok=True)
                shutil.move(str(source), str(target))
            except OSError:
                continue
            moved.append(name)
    except OSError:
        pass
    return moved


def data_dir() -> Path:
    """Where JevDive keeps its managed environment.

    On Windows the root sits beside the Squirrel install folder (``%LOCALAPPDATA%\\JevDive``),
    not inside it: JevDiveSetup.exe wipes the folder it installs into, and that used to take the
    venv, the tools and every model with it on each update. A packaged engine moves anything an
    older version left in the install folder over to the new root once (``migrate_legacy``).
    """
    override = os.environ.get("JEVDIVE_DATA")
    if override:
        return Path(override).expanduser()
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        root = base / "JevDiveData"
        if getattr(sys, "frozen", False):  # only the installed app: a checkout never moves real data
            migrate_legacy(base / "JevDive", root)
        return root
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "JevDive"
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "JevDive"


@dataclass(frozen=True)
class Component:
    id: str
    label: str
    version: str
    what: str = ""  # one line shown under the name
    url: str = ""
    sha256: str = ""
    size: int = 0  # bytes of the download
    binary: str = ""  # the file that must exist once installed (relative to its folder)
    kind: str = "zip"  # "zip": download + unpack | "venv": uv venv + engine | "bundled": copied from the app itself | "later": not yet offered
    needs: tuple[str, ...] = ()
    # companion archives (url, sha256, size) unpacked into the same folder, e.g. the CUDA runtime DLLs
    extra: tuple[tuple[str, str, int], ...] = ()
    # small files written into the folder after unpacking (relative name, content), e.g. the
    # installation declaration an engine binary expects next to its bin/ folder
    files: tuple[tuple[str, str], ...] = ()


# The local decision models run in their own Python 3.13 environment (kev needs >=3.12,<3.14;
# JevDive's venv is 3.11 and stays that way). PyTorch goes in there too.
KEV_PYTHON_VERSION = "3.13"
KEV_COMMIT = "c81e69a95987f5bc66e42914492c4e1da675b98e"
KEV_VERSION = "0.1.0"
KEV_TARGET = f"kev[serve] @ git+https://github.com/jaredpalmer/kev.git@{KEV_COMMIT}"
# PyTorch 2.8.0 for CUDA 12.8 on CPython 3.13, Windows x64 - the build the Kev checkpoint runs on.
TORCH_VERSION = "2.8.0+cu128"
TORCH_URL = "https://download.pytorch.org/whl/cu128/torch-2.8.0%2Bcu128-cp313-cp313-win_amd64.whl"
TORCH_SHA256 = "9e20646802b7fc295c1f8b45fefcfc9fb2e4ec9cbe8593443cd2b9cc307c8405"
TORCH_SIZE = 3461390892

# Pinned versions. Bump one here and the status check notices on the next start.
MANIFEST: tuple[Component, ...] = (
    Component(
        "uv",
        "uv",
        "0.14.0",
        what="Creates JevDive's private Python environment.",
        url="https://github.com/astral-sh/uv/releases/download/0.14.0/uv-x86_64-pc-windows-msvc.zip",
        sha256="4599e5fcab7f4eb1c1524c2ead0a95f825971b5d32015cdc22477193b4b7e27f",
        size=15809813,
        binary="uv.exe",
    ),
    Component(
        "venv",
        "Python environment",
        __version__,
        what="JevDive's own Python environment with its engine dependencies.",
        kind="venv",
        needs=("uv",),
    ),
    Component(
        "llama-server",
        "llama-server (CUDA)",
        "b13599+cuda12.4",
        what="Runs local Kev decision models and local LLMs on the GPU (never the CPU).",
        url="https://github.com/ggml-org/llama.cpp/releases/download/b13599/llama-b13599-bin-win-cuda-12.4-x64.zip",
        sha256="a98b4dce92cdc2d72bef3e29b4199cc8c5ebfd469e36fc2c1c8e41081aeb21c9",
        size=407689630,
        binary="llama-server.exe",
        extra=(
            (
                "https://github.com/ggml-org/llama.cpp/releases/download/b13599/cudart-llama-bin-win-cuda-12.4-x64.zip",
                "8c79a9b226de4b3cacfd1f83d24f962d0773be79f1e7b75c6af4ded7e32ae1d6",
                391443627,
            ),
        ),
    ),
    Component(
        "magnitude-inference",
        "JevDive Inference engine",
        "0.3.48",
        what="Runs local LLMs on the GPU: quant choice, drafter pairing, expert streaming.",
        url=(
            "https://github.com/magnitudedev/magnitude/releases/download/"
            "%40magnitudedev%2Fcli%400.3.48/magnitude-icn-base-windows-x64-msvc.tar.gz"
        ),
        sha256="4ad9ab89d5bb63d95a1c87fa7ca1104d22d3f5d42589edf010bc39d4c622c9bd",
        size=189009265,
        binary="bin/magnitude-inference.exe",
        files=(
            (
                "installation.json",
                '{"nativeBuild":"0.1.0+src.5ec2583947c2971e3ddceef9","schemaVersion":1}',
            ),
        ),
    ),
    Component(
        "cua-driver",
        "cua-driver",
        "0.84.0",
        what="Sees the screen and moves the real mouse and keyboard.",
        url="https://github.com/trycua/cua/releases/download/cua-driver-rs-v0.84.0/cua-driver-rs-0.84.0-windows-x86_64-binary.zip",
        sha256="2a5851a2e7dc54d9d6704e62326e8e75b877baf9d23bef5449de6c224a411068",
        size=33775039,
        binary="cua-driver.exe",
    ),
    Component(
        "jevdive-stt",
        "Speech to text (jevdive-stt)",
        __version__,
        what="Streams your voice into JevDive: live partials and finals from the microphone.",
        kind="bundled",
        binary="jevdive-stt.exe",
    ),
    Component(
        "kev-python",
        "Python 3.13 (Kev runtime)",
        KEV_PYTHON_VERSION,
        what="The Python version Kev and the other local models need; JevDive's own environment stays on 3.11.",
        kind="kev-python",
        needs=("uv",),
    ),
    Component(
        "torch",
        "PyTorch (CUDA)",
        TORCH_VERSION,
        what="Runs local Kev decision models on the GPU. Downloaded into the Kev environment.",
        url=TORCH_URL,
        sha256=TORCH_SHA256,
        size=TORCH_SIZE,
        kind="torch",
        needs=("kev-python",),
    ),
    Component(
        "kev",
        "Kev (local decision model)",
        KEV_VERSION,
        what="The local decision model server; runs with PyTorch in the Python 3.13 Kev environment.",
        kind="kev",
        needs=("torch",),
    ),
)


# The interpreter the venv is built from, a python-build-standalone release. A release carries the
# archive beside the engine (packaging/bundle.py downloads and checks it), so a fresh install
# unpacks it and never asks uv to fetch Python; without an archive uv fetches 3.11 itself.
PYTHON_VERSION = "3.11.15"
PYTHON_BUILD = "20260510"
PYTHON_URL = (
    "https://github.com/astral-sh/python-build-standalone/releases/download/"
    f"{PYTHON_BUILD}/cpython-{PYTHON_VERSION}%2B{PYTHON_BUILD}-x86_64-pc-windows-msvc-install_only.tar.gz"
)
PYTHON_SHA256 = "c0d6d9da1286640790c07f32c74516486c4ccd170a65952eebb3e125c34e6c67"
PYTHON_ARCHIVE = f"python-{PYTHON_VERSION}-win-x64.tar.gz"  # beside the engine in a release
WHEELHOUSE = "wheels"  # beside the engine in a release: every wheel jevdive[typesafe] needs, offline


class SetupError(RuntimeError):
    """Something went wrong installing a component; the message is shown as-is."""


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def _human_bytes(count: int) -> str:
    value = float(count)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


class Setup:
    """Inspects and installs the managed environment under one folder."""

    def __init__(
        self,
        root: Path | None = None,
        manifest: Iterable[Component] = MANIFEST,
        *,
        runner: Callable[..., Any] | None = None,
        bundle: Path | None = None,
    ) -> None:
        self.root = Path(root) if root else data_dir()
        self.manifest = tuple(manifest)
        self._runner = runner
        self._bundle = Path(bundle) if bundle else None  # the files a release carries beside the engine
        self._lock = threading.Lock()
        self._gate = threading.Lock()
        self._running = False
        self._busy: str | None = None
        self._errors: dict[str, str] = {}
        self._record_path = self.root / "setup.json"

    # -- where things live -------------------------------------------------------

    def component(self, cid: str) -> Component:
        for c in self.manifest:
            if c.id == cid:
                return c
        raise ValueError(f"unknown component {cid!r}")

    def folder(self, c: Component) -> Path:
        if c.kind in ("zip", "bundled"):
            return self.root / "tools" / c.id
        if c.kind in ("kev-python", "torch", "kev"):
            return self.root / "kev"  # one shared Python 3.13 environment for the local models
        return self.root / c.id

    def binary(self, c: Component) -> Path | None:
        if c.kind in ("zip", "bundled"):
            return self.folder(c) / c.binary
        if c.kind in ("venv", "kev-python", "torch", "kev"):
            return self.folder(c) / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
        return None

    def path_for(self, cid: str) -> Path:
        return self.folder(self.component(cid))

    # -- record of what was installed -------------------------------------------

    def _record(self) -> dict:
        try:
            data = json.loads(self._record_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_record(self, record: dict) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self._record_path.write_text(json.dumps(record, indent=1), encoding="utf-8")

    def _remember(self, c: Component) -> None:
        record = self._record()
        installed = record.setdefault("installed", {})
        installed[c.id] = {"version": c.version, "sha256": c.sha256, "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
        record.setdefault("errors", {}).pop(c.id, None)
        self._save_record(record)
        self._errors.pop(c.id, None)

    def installed_version(self, c: Component) -> str | None:
        """The pinned version when that exact version is on disk, otherwise None."""
        if c.kind == "later":
            return None
        entry = self._record().get("installed", {}).get(c.id)
        if not isinstance(entry, dict) or entry.get("version") != c.version:
            return None
        binary = self.binary(c)
        return c.version if binary is not None and binary.exists() else None

    def disk_bytes(self, c: Component) -> int:
        if c.kind in ("torch", "kev"):
            return 0  # lives inside the Kev environment, whose folder the python-kev row already counts
        folder = self.folder(c)
        if not folder.exists():
            return 0
        total = 0
        for dirpath, _dirs, files in os.walk(folder):
            for name in files:
                try:
                    total += os.path.getsize(os.path.join(dirpath, name))
                except OSError:
                    pass
        return total

    # -- status ------------------------------------------------------------------

    def ready(self) -> bool:
        return all(self.installed_version(c) for c in self.manifest if c.kind != "later")

    def status(self) -> dict:
        rows = []
        total = 0
        for c in self.manifest:
            version = self.installed_version(c)
            size = self.disk_bytes(c) if c.kind != "later" else 0
            total += size
            if c.kind == "later":
                state = "later"
            elif self._busy == c.id:
                state = "busy"
            elif version:
                state = "installed"
            elif c.id in self._errors:
                state = "error"
            else:
                state = "missing"
            rows.append(
                {
                    "id": c.id,
                    "label": c.label,
                    "what": c.what,
                    "kind": c.kind,
                    "version": c.version,
                    "installed_version": version,
                    "state": state,
                    "error": self._errors.get(c.id, ""),
                    "download_bytes": c.size,
                    "disk_bytes": size,
                    "path": str(self.folder(c)) if c.kind != "later" else "",
                    "needs": list(c.needs),
                }
            )
        return {"root": str(self.root), "components": rows, "total_bytes": total, "ready": self.ready(), "busy": self._busy}

    # -- installing --------------------------------------------------------------

    def install_async(self, target: str, emit: Callable[[dict], None]) -> None:
        """Install one component by id, or everything with "all". Progress arrives as events."""
        if target in ("", "all"):
            ids = [c.id for c in self.manifest if c.kind != "later"]
        else:
            c = self.component(target)
            if c.kind == "later":
                raise ValueError(f"{c.label} is not available yet")
            ids = [c.id]
        with self._gate:
            if self._running:
                raise RuntimeError("An install is already running")
            self._running = True
        thread = threading.Thread(target=self._run_many, args=(ids, emit), daemon=True, name="jevdive-setup")
        thread.start()

    def install(self, ids: Iterable[str] | None = None, emit: Callable[[dict], None] | None = None) -> list[dict]:
        """Install the named components (default: everything that is not "later"), in order."""
        emit = emit or (lambda event: None)
        wanted = list(ids) if ids else [c.id for c in self.manifest if c.kind != "later"]
        results: list[dict] = []
        for cid in wanted:
            c = self.component(cid)
            for dep in c.needs:
                dep_component = self.component(dep)
                if dep not in [r["id"] for r in results] and self.installed_version(dep_component) is None:
                    results.extend(self._install_one(dep_component, emit))
            results.extend(self._install_one(c, emit))
        return results

    def _run_many(self, ids: list[str], emit: Callable[[dict], None]) -> None:
        try:
            self.install(ids, emit)
        finally:
            with self._gate:
                self._running = False

    def _install_one(self, c: Component, emit: Callable[[dict], None]) -> list[dict]:
        if c.kind == "later":
            return [{"id": c.id, "ok": False, "error": f"{c.label} is not available yet"}]
        if self.installed_version(c) is not None:
            emit({"type": "setup", "id": c.id, "state": "installed", "done": 1, "total": 1, "text": "Already installed."})
            return [{"id": c.id, "ok": True}]

        def progress(*, state: str = "", done: int = 0, total: int = 0, text: str = "") -> None:
            event = {"type": "setup", "id": c.id, "state": state or "installing", "done": done, "total": total, "text": text}
            emit(event)

        with self._lock:
            self._busy = c.id
            self._errors.pop(c.id, None)
            progress(state="starting", total=c.size, text="Starting…")
            try:
                if c.kind == "zip":
                    self._install_zip(c, progress)
                elif c.kind == "bundled":
                    self._install_bundled(c, progress)
                elif c.kind == "venv":
                    self._install_venv(c, progress)
                elif c.kind == "kev-python":
                    self._install_kev_python(c, progress)
                elif c.kind == "torch":
                    self._install_torch(c, progress)
                elif c.kind == "kev":
                    self._install_kev(c, progress)
                else:
                    raise SetupError(f"unknown component kind {c.kind!r}")
                self._remember(c)
                progress(state="done", done=1, total=1, text="Installed.")
                return [{"id": c.id, "ok": True}]
            except Exception as error:  # the message is shown in Settings; the app keeps running
                message = str(error) or type(error).__name__
                self._errors[c.id] = message
                record = self._record()
                record.setdefault("errors", {})[c.id] = message
                try:
                    self._save_record(record)
                except OSError:
                    pass
                progress(state="error", text=message)
                return [{"id": c.id, "ok": False, "error": message}]
            finally:
                self._busy = None

    # -- a file that ships with the app -----------------------------------------------

    def _install_bundled(self, c: Component, progress: Progress) -> None:
        """Copy a file that rides inside the app (jevdive-stt.exe) into tools/<id>/."""
        source = self._bundled_file(c.binary)
        if source is None:
            raise SetupError(
                f"{c.label} ships with the installer but {c.binary} is not beside the engine in this copy"
            )
        progress(state="installing", done=1, total=1, text="Copying…")
        tools = self.root / "tools"
        staging = tools / f".{c.id}.new"
        old = tools / f".{c.id}.old"
        shutil.rmtree(staging, ignore_errors=True)
        shutil.rmtree(old, ignore_errors=True)
        staging.mkdir(parents=True)
        try:
            shutil.copy2(source, staging / c.binary)
            destination = tools / c.id
            if destination.exists():
                destination.replace(old)
            staging.replace(destination)
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            if old.exists() and not (tools / c.id).exists():
                old.replace(tools / c.id)  # put the previous copy back
            raise
        finally:
            shutil.rmtree(old, ignore_errors=True)
            shutil.rmtree(staging, ignore_errors=True)

    # -- a zip download ----------------------------------------------------------

    def _install_zip(self, c: Component, progress: Progress) -> None:
        if not c.url or not c.sha256:
            raise SetupError(f"{c.label} has no pinned download")
        suffix = ".tar.gz" if c.url.lower().endswith((".tar.gz", ".tgz")) else ".zip"
        archive = self._bundled_archive(c)
        carried = archive is not None  # the installer brought it: the file is the app's, not ours
        if carried:
            if _sha256_file(archive).lower() != c.sha256.lower():
                raise SetupError(f"{c.label}: the archive beside the engine is not the pinned file")
            progress(state="copying", total=c.size, text="Reading the copy shipped with JevDive…")
        else:
            archive = self.root / "downloads" / f"{c.id}-{c.version}{suffix}"
            self._download(c.url, archive, c.sha256, c.size, progress)
        progress(state="extracting", text="Unpacking…")
        tools = self.root / "tools"
        staging = tools / f".{c.id}.new"
        old = tools / f".{c.id}.old"
        shutil.rmtree(staging, ignore_errors=True)
        shutil.rmtree(old, ignore_errors=True)
        staging.mkdir(parents=True)
        try:
            if suffix == ".tar.gz":
                with tarfile.open(archive, "r:gz") as bundle:
                    self._extract_tar(bundle, staging)
            else:
                with zipfile.ZipFile(archive) as bundle:
                    self._extract(bundle, staging)
            for index, (url, sha256, size) in enumerate(c.extra):
                companion = self._bundled_archive(c, index)
                carried_extra = companion is not None
                if carried_extra:
                    if _sha256_file(companion).lower() != sha256.lower():
                        raise SetupError(f"{c.label}: companion {index} beside the engine is not the pinned file")
                else:
                    companion = self.root / "downloads" / f"{c.id}-{c.version}-extra{index}.zip"
                    self._download(url, companion, sha256, size, progress)
                with zipfile.ZipFile(companion) as bundle:
                    self._extract(bundle, staging)
                if not carried_extra:
                    companion.unlink(missing_ok=True)
            source = self._root_of(staging, c.binary)
            destination = tools / c.id
            if destination.exists():
                destination.replace(old)
            source.replace(destination)
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            if old.exists() and not (tools / c.id).exists():
                old.replace(tools / c.id)  # put the previous copy back
            raise
        finally:
            shutil.rmtree(staging, ignore_errors=True)
            shutil.rmtree(old, ignore_errors=True)
            if not carried:
                archive.unlink(missing_ok=True)
        for name, content in c.files:
            written = (tools / c.id / name).resolve()
            if tools.resolve() not in written.parents:
                raise SetupError(f"refusing to write {name!r}")
            written.parent.mkdir(parents=True, exist_ok=True)
            written.write_text(content, encoding="utf-8")
        binary = self.binary(c)
        if binary is None or not binary.exists():
            raise SetupError(f"{c.label} unpacked without {c.binary}")

    @staticmethod
    def _extract(bundle: zipfile.ZipFile, target: Path) -> None:
        root = target.resolve()
        for member in bundle.infolist():
            name = Path(member.filename.replace("\\", "/"))
            if name.is_absolute() or ".." in name.parts:
                raise SetupError(f"refusing to unpack {member.filename!r}")
            destination = (target / name).resolve()
            if root != destination and root not in destination.parents:
                raise SetupError(f"refusing to unpack {member.filename!r}")
            bundle.extract(member, target)

    @staticmethod
    def _extract_tar(bundle: tarfile.TarFile, target: Path) -> None:
        root = target.resolve()
        for member in bundle.getmembers():
            name = Path(member.name.replace("\\", "/"))
            if name.is_absolute() or ".." in name.parts:
                raise SetupError(f"refusing to unpack {member.name!r}")
            destination = (target / name).resolve()
            if root != destination and root not in destination.parents:
                raise SetupError(f"refusing to unpack {member.name!r}")
        try:
            bundle.extractall(target, filter="data")  # Python 3.12+ (and 3.11.4+): refuse odd members
        except TypeError:  # older interpreters have no extraction filters
            bundle.extractall(target)

    @staticmethod
    def _root_of(staging: Path, binary: str) -> Path:
        """The folder that holds the binary: staging itself, or the folder inside it.

        ``binary`` may be nested (``bin/magnitude-inference.exe``); the folder
        that gets installed is the one the whole tree hangs from.
        """
        if (staging / binary).exists():
            return staging
        found = sorted(staging.rglob(binary))
        if not found:
            return staging
        root = found[0].parent
        for _ in range(len(Path(binary).parts) - 1):
            root = root.parent
        return root

    # -- downloads that resume and are checked ----------------------------------

    def _download(self, url: str, dest: Path, sha256: str, size: int, progress: Progress) -> Path:
        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.with_name(dest.name + ".part")
        error: Exception | None = None
        have = part.stat().st_size if part.exists() else 0
        for attempt in range(ATTEMPTS):
            have = part.stat().st_size if part.exists() else 0
            if size and have > size:
                part.unlink()
                have = 0
            if size and have == size:
                break
            headers = {"User-Agent": USER_AGENT}
            if have:
                headers["Range"] = f"bytes={have}-"
            request = urllib.request.Request(url, headers=headers)
            try:
                with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
                    if response.status == 206:
                        mode, total = "ab", have + int(response.headers.get("Content-Length") or 0)
                    else:
                        mode, have = "wb", 0
                        total = int(response.headers.get("Content-Length") or 0) or size
                    with open(part, mode) as out:
                        while chunk := response.read(CHUNK):
                            out.write(chunk)
                            have += len(chunk)
                            progress(state="downloading", done=have, total=total)
                    if total and have < total:
                        raise OSError(f"the connection closed after {have} of {total} bytes")
                error = None
                break
            except (urllib.error.URLError, OSError, TimeoutError, http.client.HTTPException) as failure:
                error = failure
                time.sleep(0.5 * (attempt + 1))
        if error is not None:
            raise SetupError(f"Download failed: {error}")
        progress(state="verifying", done=have, total=have, text="Checking the checksum…")
        digest = _sha256_file(part)
        if digest.lower() != sha256.lower():
            part.unlink(missing_ok=True)
            raise SetupError(f"Checksum mismatch for {dest.name}: got {digest[:12]}…, expected {sha256[:12]}…")
        part.replace(dest)
        return dest

    # -- the private venv --------------------------------------------------------

    def _uv(self) -> Path:
        uv = self.component("uv") if any(c.id == "uv" for c in self.manifest) else None
        if uv is not None:
            binary = self.binary(uv)
            if binary is not None and binary.exists():
                return binary
        found = shutil.which("uv")
        if found:
            return Path(found)
        raise SetupError("uv is not installed yet")

    def _engine_target(self) -> list[str]:
        """Install this checkout when there is one, the wheel shipped with the app, or PyPI.

        The typesafe extra brings the TypeSafe Jev SDK, the default cloud decision provider, so a
        fresh install's default chain (Jev -> the local Kev server) works without a pip command.
        JevDive is not on PyPI: a release carries the whole wheelhouse beside the frozen engine
        (packaging/bundle.py: every wheel jevdive[typesafe,speak] needs plus this version's own), so an
        installed copy installs that exact version with ``--offline --no-index``; a release without
        the wheelhouse still gets the single bundled wheel.
        """
        if self._bundle is None:  # a checkout installs itself; an installed copy uses what it carries
            repo = Path(__file__).resolve().parents[2]
            pyproject = repo / "pyproject.toml"
            try:
                if pyproject.exists() and 'name = "jevdive"' in pyproject.read_text(encoding="utf-8"):
                    return ["-e", f"{repo}[typesafe,speak]"]
            except OSError:
                pass
        wheelhouse = self._bundled_dir(WHEELHOUSE)
        if wheelhouse is not None and (wheelhouse / f"jevdive-{__version__}-py3-none-any.whl").is_file():
            return [
                "--offline",
                "--no-index",
                "--find-links",
                str(wheelhouse),
                f"jevdive[typesafe,speak]=={__version__}",
            ]
        wheel = self._bundled_wheel()
        if wheel is not None:
            return [f"{wheel}[typesafe,speak]"]
        return [f"jevdive[typesafe,speak]=={__version__}"]

    def _bundled_roots(self) -> list[Path]:
        """Folders that carry the files shipped beside the engine: resources/jevdive-engine in an
        installed copy, dist/jevdive-engine in a checkout, stt/bin for a dev build of the sidecar."""
        if self._bundle is not None:  # tests and a checkout pointing at a staged release folder
            return [self._bundle]
        roots: list[Path] = []
        if getattr(sys, "frozen", False):
            roots.append(Path(sys.executable).resolve().parent)  # dist/jevdive-engine, resources/jevdive-engine
            meipass = getattr(sys, "_MEIPASS", None)
            if meipass:
                inner = Path(meipass)
                roots.extend([inner, inner.parent, inner.parent.parent])
        repo = Path(__file__).resolve().parents[2]  # a checkout: tests and dev runs never sit inside the app
        roots.extend([repo / "dist" / "jevdive-engine", repo / "stt" / "bin"])
        return roots

    def _bundled_file(self, name: str) -> Path | None:
        """A file that ships with the app itself (the jevdive wheel, jevdive-stt.exe), if this copy has it."""
        for root in self._bundled_roots():
            candidate = root / name
            try:
                if candidate.is_file():
                    return candidate
            except OSError:
                continue
        return None

    def _bundled_wheel(self) -> Path | None:
        """The jevdive wheel of this exact version that ships beside the frozen engine, if any."""
        return self._bundled_file(f"jevdive-{__version__}-py3-none-any.whl")

    def _bundled_dir(self, name: str) -> Path | None:
        """A folder that ships beside the engine (``wheels``), if this copy carries it."""
        for root in self._bundled_roots():
            candidate = root / name
            try:
                if candidate.is_dir():
                    return candidate
            except OSError:
                continue
        return None

    def _bundled_archive(self, c: Component, index: int | None = None) -> Path | None:
        """A release archive for this component that rides beside the engine (no download needed).

        ``index`` selects a companion archive by its position in ``c.extra`` (the CUDA DLLs); the
        names are the same as the files Setup itself would have downloaded.
        """
        suffix = ".tar.gz" if c.url.lower().endswith((".tar.gz", ".tgz")) else ".zip"
        name = f"{c.id}-{c.version}{suffix}" if index is None else f"{c.id}-{c.version}-extra{index}.zip"
        return self._bundled_file(name)

    @staticmethod
    def _interpreter_under(folder: Path) -> Path | None:
        """The interpreter in an unpacked Python tree: the shallowest python.exe outside Lib/.

        A python-build-standalone tree also carries venv helper stubs under Lib/venv/scripts; the
        interpreter that creates environments is the one at the top (python/python.exe).
        """
        found = [
            path
            for path in folder.rglob("python.exe")
            if "Lib" not in path.relative_to(folder).parts
        ]
        if not found:
            return None
        return sorted(found, key=lambda path: (len(path.relative_to(folder).parts), str(path)))[0]

    def _bundled_python(self, progress: Progress) -> Path | None:
        """The interpreter for the venv: already unpacked under python/, or the archive beside the engine."""
        python_dir = self.root / "python"
        cached = self._interpreter_under(python_dir) if python_dir.is_dir() else None
        if cached is not None:
            return cached
        archive = self._bundled_file(PYTHON_ARCHIVE)
        if archive is None:
            return None  # uv fetches 3.11 itself
        if PYTHON_SHA256 and _sha256_file(archive).lower() != PYTHON_SHA256.lower():
            raise SetupError(f"The Python {PYTHON_VERSION} archive beside the engine is not the pinned file")
        progress(state="installing", text=f"Unpacking Python {PYTHON_VERSION}…")
        python_dir.mkdir(parents=True, exist_ok=True)
        with tarfile.open(archive, "r:gz") as bundle:
            self._extract_tar(bundle, python_dir)
        found = self._interpreter_under(python_dir)
        if found is None:
            raise SetupError(f"The Python {PYTHON_VERSION} archive beside the engine has no python.exe")
        return found

    def _install_venv(self, c: Component, progress: Progress) -> None:
        uv = self._uv()
        venv = self.folder(c)
        env = {
            **os.environ,
            "UV_PYTHON_INSTALL_DIR": str(self.root / "python"),
            "UV_CACHE_DIR": str(self.root / "cache" / "uv"),
            "UV_NO_PROGRESS": "1",
        }
        binary = self.binary(c)
        assert binary is not None
        if not binary.exists():
            progress(state="installing", text="Creating the Python environment…")
            python = self._bundled_python(progress)
            chosen = str(python) if python is not None else "3.11"
            self._run([str(uv), "venv", str(venv), "--python", chosen], env, progress)
        progress(state="installing", text="Installing JevDive's engine…")
        self._run([str(uv), "pip", "install", "--python", str(binary), *self._engine_target()], env, progress)
        if not binary.exists():
            raise SetupError("The Python environment did not appear where expected")

    # -- the Kev environment: Python 3.13, PyTorch CUDA, kev itself ---------------------

    def _uv_env(self) -> dict[str, str]:
        # drop any outer interpreter's paths so uv / the new environment only see their own packages
        env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV")}
        env.update(
            {
                "UV_PYTHON_INSTALL_DIR": str(self.root / "python"),
                "UV_CACHE_DIR": str(self.root / "cache" / "uv"),
                "UV_NO_PROGRESS": "1",
            }
        )
        return env

    def kev_python(self) -> Path:
        """The Python 3.13 interpreter of the Kev environment (Kev and PyTorch live in it)."""
        return self.root / "kev" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")

    def _install_kev_python(self, c: Component, progress: Progress) -> None:
        """A Python 3.13 environment for the local models: kev needs >=3.12,<3.14, JevDive's venv is 3.11."""
        uv = self._uv()
        binary = self.binary(c)
        assert binary is not None
        if not binary.exists():
            progress(state="installing", text=f"Creating the Kev environment on Python {KEV_PYTHON_VERSION}…")
            self._run([str(uv), "venv", str(self.folder(c)), "--python", KEV_PYTHON_VERSION], self._uv_env(), progress)
        if not binary.exists():
            raise SetupError(f"The Python {KEV_PYTHON_VERSION} Kev environment did not appear where expected")

    def _install_torch(self, c: Component, progress: Progress) -> None:
        """Download the pinned PyTorch wheel (with progress) and install it into the Kev environment."""
        binary = self.binary(c)
        assert binary is not None
        if not binary.exists():
            raise SetupError(f"{c.label} needs the Kev runtime (Python {KEV_PYTHON_VERSION}) first")
        if not c.url or not c.sha256:
            raise SetupError(f"{c.label} has no pinned download")
        name = urllib.parse.unquote(c.url.rsplit("/", 1)[-1])
        wheel = self._bundled_file(name)
        carried = wheel is not None  # a release may carry the wheel beside the engine
        if carried:
            if _sha256_file(wheel).lower() != c.sha256.lower():
                raise SetupError(f"{c.label}: the wheel beside the engine is not the pinned file")
            progress(state="copying", total=c.size, text="Reading the PyTorch wheel shipped with JevDive…")
        else:
            wheel = self.root / "downloads" / name
            have = wheel.stat().st_size if wheel.exists() else 0
            if not (c.size and have == c.size):
                if wheel.exists():
                    wheel.unlink()  # a short or foreign file: start over, the download verifies the checksum
                wheel = self._download(c.url, wheel, c.sha256, c.size, progress)
        progress(state="installing", text="Installing PyTorch into the Kev environment…")
        env = self._uv_env()
        try:
            self._run([str(self._uv()), "pip", "install", "--python", str(binary), str(wheel)], env, progress)
        finally:
            if not carried:
                wheel.unlink(missing_ok=True)  # 3.5 GB: nothing needs the wheel once it is installed
        self._run([str(binary), "-c", "import torch; assert torch.version.cuda, 'not the CUDA build'"], env, progress)

    def _install_kev(self, c: Component, progress: Progress) -> None:
        """Install kev itself (the local decision-model server) into the Kev environment."""
        binary = self.binary(c)
        assert binary is not None
        if not binary.exists():
            raise SetupError(f"{c.label} needs the Kev runtime (Python {KEV_PYTHON_VERSION}) first")
        progress(state="installing", text="Installing Kev into the Kev environment…")
        env = self._uv_env()
        self._run([str(self._uv()), "pip", "install", "--python", str(binary), KEV_TARGET], env, progress)
        self._run([str(binary), "-c", "import kev, torch"], env, progress)

    def _run(self, args: list[str], env: dict[str, str], progress: Progress) -> None:
        progress(state="installing", text=f"$ {' '.join(args[:3])} …")
        if self._runner is not None:
            result = self._runner(args, env=env, capture_output=True, text=True)
            if result.returncode != 0:
                raise SetupError(_last_lines((result.stderr or "") + (result.stdout or "")) or f"{args[0]} failed")
            return
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
        proc = subprocess.Popen(
            args,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=creationflags,
        )
        tail: list[str] = []
        assert proc.stdout is not None
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            tail.append(line)
            tail = tail[-5:]
            progress(state="installing", text=line[:200])
        code = proc.wait()
        if code != 0:
            raise SetupError(_last_lines("\n".join(tail)) or f"{args[0]} exited with code {code}")


def _last_lines(text: str, count: int = 3) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return " / ".join(lines[-count:])
