"""Stage the pinned tools a release carries beside the engine.

Run from ``packaging/build_engine.ps1`` after the engine and its wheel exist. It downloads every
pinned archive in ``setup.MANIFEST`` plus the Python interpreter archive and builds the wheelhouse
(every wheel ``jevdive[typesafe]`` needs, including this version's own) into the engine folder, so
JevDiveSetup.exe is the whole program: Setup copies and unpacks what sits beside the engine and
only models are downloaded later, from inside the app.

    python packaging/bundle.py --engine dist/jevdive-engine
"""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

from jevdive import __version__
from jevdive.setup import MANIFEST, PYTHON_ARCHIVE, PYTHON_SHA256, PYTHON_URL, PYTHON_VERSION, WHEELHOUSE

CHUNK = 1 << 18


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def fetch(url: str, destination: Path, sha256: str) -> Path:
    """Download ``url`` to ``destination`` unless a file matching ``sha256`` is already there."""
    if destination.is_file() and sha256_file(destination).lower() == sha256.lower():
        print(f"  {destination.name}: already staged")
        return destination
    destination.parent.mkdir(parents=True, exist_ok=True)
    part = destination.with_suffix(destination.suffix + ".part")
    print(f"  {destination.name}: downloading {url}")
    request = urllib.request.Request(url, headers={"User-Agent": "JevDive bundle"})
    with urllib.request.urlopen(request, timeout=120) as response, open(part, "wb") as handle:
        shutil.copyfileobj(response, handle, CHUNK)
    got = sha256_file(part)
    if got.lower() != sha256.lower():
        part.unlink(missing_ok=True)
        raise SystemExit(f"checksum mismatch for {destination.name}: got {got}, expected {sha256}")
    part.replace(destination)
    return destination


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", default="dist/jevdive-engine", help="the engine folder the app packs as a resource")
    args = parser.parse_args()
    engine = Path(args.engine).resolve()
    if not engine.is_dir():
        raise SystemExit(f"{engine} is missing - build the engine first")

    wanted = tuple(int(part) for part in PYTHON_VERSION.split(".")[:2])
    if sys.version_info[:2] != wanted:
        raise SystemExit(
            f"bundle.py must run on Python {PYTHON_VERSION} - the wheelhouse is built for the bundled "
            f"interpreter, and this is {sys.version.split()[0]}"
        )

    print("Staging the pinned archives beside the engine:")
    for component in MANIFEST:
        if component.kind != "zip" or not component.url or not component.sha256:
            continue
        suffix = ".tar.gz" if component.url.lower().endswith((".tar.gz", ".tgz")) else ".zip"
        fetch(component.url, engine / f"{component.id}-{component.version}{suffix}", component.sha256)
        for index, (url, sha256, _size) in enumerate(component.extra):
            fetch(url, engine / f"{component.id}-{component.version}-extra{index}.zip", sha256)
    fetch(PYTHON_URL, engine / PYTHON_ARCHIVE, PYTHON_SHA256)

    wheel = engine / f"jevdive-{__version__}-py3-none-any.whl"
    if not wheel.is_file():
        raise SystemExit(f"{wheel} is missing - build the jevdive wheel into the engine folder first")
    wheels = engine / WHEELHOUSE
    print(f"Building the wheelhouse ({WHEELHOUSE}) for jevdive[typesafe,speak]=={__version__}:")
    shutil.rmtree(wheels, ignore_errors=True)
    wheels.mkdir(parents=True)
    # The wheelhouse is for the interpreter the bundle ships (CPython 3.11), so this script must
    # run on that same version: pip would otherwise put cp312-only wheels (pillow) in the house
    # and Setup's bundled 3.11 could not install from it. (pip's --python-version can only be used
    # with --only-binary=:all:, which drops the sdist-only dependencies pyautogui needs.)
    command = [
        sys.executable,
        "-m",
        "pip",
        "wheel",
        "--quiet",
        "--find-links",
        str(engine),
        "--wheel-dir",
        str(wheels),
        f"jevdive[typesafe,speak]=={__version__}",
    ]
    result = subprocess.run(command, env={**os.environ, "PIP_DISABLE_PIP_VERSION_CHECK": "1"})
    if result.returncode != 0:
        raise SystemExit("pip wheel failed for the wheelhouse")
    bundled = list(wheels.glob("*.whl"))
    if not (wheels / wheel.name).is_file():
        shutil.copy2(wheel, wheels / wheel.name)
        bundled.append(wheel)
    if len(bundled) < 2:
        raise SystemExit("the wheelhouse came out empty")
    total = sum(path.stat().st_size for path in engine.rglob("*") if path.is_file())
    print(f"Bundle ready: {len(bundled)} wheels, {total / (1024 ** 3):.2f} GB beside the engine in {engine}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
