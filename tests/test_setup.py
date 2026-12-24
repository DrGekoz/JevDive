import hashlib
import io
import json
import sys
import tarfile
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from jevdive.config import Config
from jevdive.engine import Engine
from jevdive import __version__
from jevdive import setup as setup_py
from jevdive.setup import (
    KEV_TARGET,
    MANIFEST,
    PYTHON_ARCHIVE,
    WHEELHOUSE,
    Component,
    Setup,
    SetupError,
    data_dir,
    migrate_legacy,
)

TOOL = b"MZ fake tool binary" * 50


def make_zip(name="tool.exe", content=TOOL, folder=None):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as bundle:
        bundle.writestr(f"{folder}/{name}" if folder else name, content)
    return buffer.getvalue()


class FileServer:
    """Serves bytes over HTTP with Range support, and can cut a response short once."""

    def __init__(self):
        self.files: dict[str, bytes] = {}
        self.requests: list[tuple[str, str]] = []
        self.cuts: dict[str, int] = {}
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_GET(self):
                payload = outer.files.get(self.path)
                outer.requests.append((self.path, self.headers.get("Range", "")))
                if payload is None:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                start = 0
                header = self.headers.get("Range")
                if header and header.startswith("bytes="):
                    start = int(header[6:].split("-")[0])
                body = payload[start:]
                if start:
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{len(payload) - 1}/{len(payload)}")
                else:
                    self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                cut = outer.cuts.pop(self.path, None)
                if cut is not None:
                    self.wfile.write(body[:cut])
                    self.wfile.flush()
                    self.close_connection = True
                    return
                self.wfile.write(body)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.httpd.server_address[1]}{path}"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def server():
    s = FileServer()
    yield s
    s.close()


def component(server, payload, name="tool", version="1.0", **extra):
    path = f"/{name}-{version}.zip"
    server.files[path] = payload
    return Component(
        id=extra.pop("id", name),
        label=extra.pop("label", name.title()),
        version=version,
        url=server.url(path),
        sha256=hashlib.sha256(payload).hexdigest(),
        size=len(payload),
        binary=extra.pop("binary", "tool.exe"),
        **extra,
    )


def test_status_lists_missing_and_later_components(tmp_path):
    manifest = (
        Component("tool", "Tool", "1.0", url="https://example.invalid/tool.zip", sha256="0" * 64, size=10, binary="tool.exe"),
        Component("stt", "Speech to text", "0.3.0", kind="later", what="Arrives with v0.3."),
    )
    state = Setup(tmp_path, manifest).status()
    tool, stt = state["components"]
    assert (tool["state"], tool["version"], tool["disk_bytes"]) == ("missing", "1.0", 0)
    assert (stt["state"], stt["kind"]) == ("later", "later")
    assert state["ready"] is False
    assert state["root"] == str(tmp_path)


def test_install_downloads_verifies_unpacks_and_does_not_download_twice(tmp_path, server):
    c = component(server, make_zip())
    setup = Setup(tmp_path, (c,))
    events = []
    results = setup.install(["tool"], events.append)
    assert results == [{"id": "tool", "ok": True}]
    assert (tmp_path / "tools" / "tool" / "tool.exe").read_bytes() == TOOL
    assert not list((tmp_path / "downloads").glob("*.zip"))  # the archive is removed after unpacking
    assert not list(tmp_path.rglob("*.part"))
    states = [e["state"] for e in events]
    assert "downloading" in states and "verifying" in states and states[-1] == "done"
    assert any(e["state"] == "downloading" and e["done"] == c.size and e["total"] == c.size for e in events)

    state = setup.status()
    row = state["components"][0]
    assert row["state"] == "installed" and row["installed_version"] == "1.0"
    assert row["disk_bytes"] == len(TOOL)
    assert state["ready"] is True

    hits = len(server.requests)
    again = setup.install(["tool"], events.append)
    assert again == [{"id": "tool", "ok": True}]
    assert len(server.requests) == hits  # already installed: nothing is downloaded again
    assert events[-1]["state"] == "installed"


def test_checksum_mismatch_is_refused(tmp_path, server):
    good = component(server, make_zip())
    bad = Component(good.id, good.label, good.version, url=good.url, sha256="f" * 64, size=good.size, binary=good.binary)
    setup = Setup(tmp_path, (bad,))
    events = []
    results = setup.install(["tool"], events.append)
    assert results[0]["ok"] is False
    assert "Checksum mismatch" in results[0]["error"]
    assert not (tmp_path / "tools" / "tool" / "tool.exe").exists()
    assert not list(tmp_path.rglob("*.part"))
    row = setup.status()["components"][0]
    assert row["state"] == "error" and "Checksum mismatch" in row["error"]


def test_interrupted_download_resumes_with_a_range_request(tmp_path, server):
    payload = make_zip()
    c = component(server, payload)
    server.cuts[c.url.removeprefix(server.url(""))] = 200  # first response stops after 200 bytes
    setup = Setup(tmp_path, (c,))
    results = setup.install(["tool"])
    assert results == [{"id": "tool", "ok": True}]
    ranges = [rng for _, rng in server.requests]
    assert ranges[0] == "" and any(r.startswith("bytes=") for r in ranges)
    assert (tmp_path / "tools" / "tool" / "tool.exe").read_bytes() == TOOL


def test_a_finished_part_file_is_verified_without_downloading(tmp_path, server):
    payload = make_zip()
    c = component(server, payload)
    part = tmp_path / "downloads" / f"tool-{c.version}.zip.part"
    part.parent.mkdir(parents=True)
    part.write_bytes(payload)
    results = Setup(tmp_path, (c,)).install(["tool"])
    assert results == [{"id": "tool", "ok": True}]
    assert server.requests == []


def test_a_bad_part_file_is_thrown_away_and_reported(tmp_path, server):
    payload = make_zip()
    c = component(server, payload)
    part = tmp_path / "downloads" / f"tool-{c.version}.zip.part"
    part.parent.mkdir(parents=True)
    part.write_bytes(b"x" * len(payload))  # same length, wrong bytes
    results = Setup(tmp_path, (c,)).install(["tool"])
    assert results[0]["ok"] is False and "Checksum mismatch" in results[0]["error"]
    assert not part.exists()


def test_a_new_pinned_version_replaces_the_old_copy(tmp_path, server):
    old = component(server, make_zip(content=b"old"), version="1.0")
    setup = Setup(tmp_path, (old,))
    assert setup.install(["tool"])[0]["ok"]
    new = component(server, make_zip(content=b"new tool"), version="2.0")
    setup = Setup(tmp_path, (new,))
    assert setup.status()["components"][0]["state"] == "missing"  # the pin moved on
    assert setup.install(["tool"])[0]["ok"]
    assert (tmp_path / "tools" / "tool" / "tool.exe").read_bytes() == b"new tool"


def test_a_zip_with_a_top_folder_still_lands_on_the_binary(tmp_path, server):
    c = component(server, make_zip(folder="tool-1.0"))
    assert Setup(tmp_path, (c,)).install(["tool"])[0]["ok"]
    assert (tmp_path / "tools" / "tool" / "tool.exe").exists()


def test_a_zip_cannot_write_outside_its_folder(tmp_path, server):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as bundle:
        bundle.writestr("../escape.txt", "no")
    c = component(server, buffer.getvalue())
    results = Setup(tmp_path, (c,)).install(["tool"])
    assert results[0]["ok"] is False and "refusing" in results[0]["error"]
    assert not (tmp_path / "escape.txt").exists()


def test_install_async_emits_events_and_refuses_a_second_run(tmp_path, server):
    c = component(server, make_zip())
    setup = Setup(tmp_path, (c,))
    done = threading.Event()
    events = []

    def emit(event):
        events.append(event)
        if event.get("state") == "done":
            done.set()

    setup.install_async("tool", emit)
    with pytest.raises(RuntimeError, match="already running"):
        setup.install_async("tool", emit)
    assert done.wait(10)
    assert events[-1] == {"type": "setup", "id": "tool", "state": "done", "done": 1, "total": 1, "text": "Installed."}
    assert setup.status()["busy"] is None


def test_install_async_rejects_an_unknown_or_later_component(tmp_path):
    setup = Setup(tmp_path, MANIFEST)
    with pytest.raises(ValueError):
        setup.install_async("nope", lambda e: None)
    later = Setup(tmp_path, (Component("spare", "Spare", "0.0.1", kind="later"),))
    with pytest.raises(ValueError, match="not available yet"):
        later.install_async("spare", lambda e: None)


def test_bundled_component_copies_the_sidecar_from_beside_the_engine(tmp_path, monkeypatch):
    fake = tmp_path / "src" / "jevdive" / "setup.py"
    fake.parent.mkdir(parents=True)
    fake.write_text("")
    monkeypatch.setattr("jevdive.setup.__file__", str(fake))
    engine = tmp_path / "dist" / "jevdive-engine"
    engine.mkdir(parents=True)
    (engine / "jevdive-stt.exe").write_bytes(b"sidecar")
    c = Component("jevdive-stt", "Speech to text", "0.8.0", kind="bundled", binary="jevdive-stt.exe")
    setup = Setup(tmp_path / "data", (c,))
    assert setup.status()["components"][0]["state"] == "missing"
    assert setup.install(["jevdive-stt"]) == [{"id": "jevdive-stt", "ok": True}]
    installed = tmp_path / "data" / "tools" / "jevdive-stt" / "jevdive-stt.exe"
    assert installed.read_bytes() == b"sidecar"
    row = setup.status()["components"][0]
    assert (row["state"], row["version"], row["installed_version"]) == ("installed", "0.8.0", "0.8.0")


def test_a_bundled_component_without_its_file_names_the_missing_binary(tmp_path, monkeypatch):
    fake = tmp_path / "src" / "jevdive" / "setup.py"
    fake.parent.mkdir(parents=True)
    fake.write_text("")
    monkeypatch.setattr("jevdive.setup.__file__", str(fake))
    c = Component("jevdive-stt", "Speech to text", "0.8.0", kind="bundled", binary="missing-sidecar.exe")
    setup = Setup(tmp_path / "data", (c,))
    results = setup.install(["jevdive-stt"])
    assert results[0]["id"] == "jevdive-stt" and results[0]["ok"] is False
    assert "missing-sidecar.exe" in results[0]["error"]
    assert setup.status()["components"][0]["state"] == "error"


class FakeRunner:
    def __init__(self):
        self.calls = []

    def __call__(self, args, **kwargs):
        self.calls.append(args)
        if "venv" in args:
            folder = Path(args[2])
            python = folder / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
            python.parent.mkdir(parents=True, exist_ok=True)
            python.write_text("")
        return SimpleNamespace(returncode=0, stdout="", stderr="")


def test_venv_installs_uv_first_then_creates_the_environment_and_installs_the_engine(tmp_path, server):
    uv_zip = make_zip(name="uv.exe", content=b"uv")
    uv = component(server, uv_zip, id="uv", name="uv", label="uv", binary="uv.exe")
    venv = Component("venv", "Python environment", "0.1.0", kind="venv", needs=("uv",))
    runner = FakeRunner()
    setup = Setup(tmp_path, (uv, venv), runner=runner)
    results = setup.install(["venv"])
    assert [r["id"] for r in results] == ["uv", "venv"]  # the dependency came first
    assert all(r["ok"] for r in results)
    uv_exe = str(tmp_path / "tools" / "uv" / "uv.exe")
    venv_dir = str(tmp_path / "venv")
    assert runner.calls[0][:3] == [uv_exe, "venv", venv_dir]
    assert runner.calls[1][:4] == [uv_exe, "pip", "install", "--python"]
    joined = " ".join(runner.calls[1])
    assert "-e" in runner.calls[1] or "typesafe" in joined  # this checkout, or the published package
    state = setup.status()
    assert state["ready"] is True
    assert state["components"][1]["state"] == "installed"


def test_the_engine_install_asks_for_the_typesafe_extra(tmp_path):
    from packaging.requirements import Requirement

    setup = Setup(tmp_path, ())
    target = setup._engine_target()
    assert target[-1].endswith("[typesafe,speak]")  # the Jev SDK plus the voice that speaks captions
    assert target[0] == "-e" or target[-1].startswith("jevdive[typesafe,speak]==")
    if target[0] != "-e":  # the published form must be a requirement uv can parse, extras before the pin
        assert Requirement(target[-1]).extras == {"typesafe", "speak"}


def test_a_failing_install_command_is_reported_as_the_component_error(tmp_path, server):
    uv = component(server, make_zip(name="uv.exe", content=b"uv"), id="uv", name="uv", label="uv", binary="uv.exe")
    venv = Component("venv", "Python environment", "0.1.0", kind="venv", needs=("uv",))

    def runner(args, **kwargs):
        return SimpleNamespace(returncode=1, stdout="", stderr="error: No interpreter found for Python 3.11\nsecond line")

    setup = Setup(tmp_path, (uv, venv), runner=runner)
    results = setup.install(["venv"])
    assert results[-1]["ok"] is False
    assert "No interpreter found" in results[-1]["error"]
    row = setup.status()["components"][1]
    assert row["state"] == "error"


def test_data_dir_honours_jevdive_data(monkeypatch, tmp_path):
    monkeypatch.setenv("JEVDIVE_DATA", str(tmp_path / "env"))
    assert data_dir() == tmp_path / "env"
    monkeypatch.delenv("JEVDIVE_DATA")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    if sys.platform == "win32":
        assert data_dir() == tmp_path / "Local" / "JevDiveData"
    elif sys.platform == "darwin":
        assert data_dir() == Path.home() / "Library" / "Application Support" / "JevDive"
    else:
        # Linux uses XDG_DATA_HOME, never %LOCALAPPDATA%
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "share"))
        assert data_dir() == tmp_path / "share" / "JevDive"


def test_data_dir_on_windows_is_outside_the_installer_folder(monkeypatch, tmp_path):
    """Squirrel wipes %LOCALAPPDATA%\\JevDive on every setup, so no data may live there."""
    monkeypatch.delenv("JEVDIVE_DATA", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    root = data_dir()
    if sys.platform == "win32":
        assert root == tmp_path / "JevDiveData"
        assert root.parent == tmp_path and root.name != "JevDive"


def test_migrate_legacy_moves_the_old_data_root(tmp_path):
    legacy, root = tmp_path / "JevDive", tmp_path / "JevDiveData"
    (legacy / "tools" / "uv").mkdir(parents=True)
    (legacy / "tools" / "uv" / "uv.exe").write_bytes(b"uv")
    (legacy / "venv" / "Scripts").mkdir(parents=True)
    (legacy / "venv" / "Scripts" / "python.exe").write_bytes(b"py")
    (legacy / "models").mkdir()
    (legacy / "setup.json").write_text("{}", encoding="utf-8")
    (legacy / "app-0.7.0").mkdir()  # Squirrel's own files stay behind

    moved = migrate_legacy(legacy, root)
    assert sorted(moved) == ["models", "setup.json", "tools", "venv"]
    assert (root / "setup.json").read_text(encoding="utf-8") == "{}"
    assert (root / "tools" / "uv" / "uv.exe").read_bytes() == b"uv"
    assert (root / "venv" / "Scripts" / "python.exe").is_file()
    assert not (legacy / "tools").exists() and not (legacy / "setup.json").exists()
    assert (legacy / "app-0.7.0").is_dir()
    assert migrate_legacy(legacy, root) == []  # second run has nothing left to do


def test_migrate_legacy_leaves_a_root_already_in_use(tmp_path):
    legacy, root = tmp_path / "JevDive", tmp_path / "JevDiveData"
    (legacy / "tools").mkdir(parents=True)
    (legacy / "setup.json").write_text("{}", encoding="utf-8")
    root.mkdir()
    (root / "setup.json").write_text("{}", encoding="utf-8")
    assert migrate_legacy(legacy, root) == []
    assert (legacy / "tools").is_dir()


def test_migrate_legacy_without_an_old_folder_does_nothing(tmp_path):
    assert migrate_legacy(tmp_path / "missing", tmp_path / "root") == []
    assert not (tmp_path / "root").exists()


def test_engine_exposes_setup_status_and_install(tmp_path, server):
    events = []
    engine = Engine(Config(provider="openai", model="m", api_key="sk-test"), events.append, lambda e: None)
    engine.setup = Setup(tmp_path, (component(server, make_zip()),))

    engine.handle_line(json.dumps({"type": "hello", "id": 1}))
    hello = next(e for e in events if e.get("type") == "reply" and e.get("id") == 1)
    assert hello["ok"] and hello["result"]["setup_ready"] is False

    engine.handle_line(json.dumps({"type": "setup.status", "id": 2}))
    status = next(e for e in events if e.get("type") == "reply" and e.get("id") == 2)
    assert status["ok"] and status["result"]["components"][0]["state"] == "missing"

    engine.handle_line(json.dumps({"type": "setup.install", "id": 3, "component": "nope"}))
    engine.handle_line(json.dumps({"type": "setup.install", "id": 4, "component": "tool"}))
    engine.handle_line(json.dumps({"type": "setup.install", "id": 5, "component": "tool"}))
    replies = {e["id"]: e for e in events if e.get("type") == "reply" and e.get("id") in (3, 4, 5)}
    assert replies[3]["ok"] is False  # unknown component
    assert replies[4]["ok"] is True
    assert replies[5]["ok"] is False  # a second install while one runs is refused

    deadline = threading.Event()
    for _ in range(200):
        if any(e.get("type") == "setup" and e.get("state") == "done" for e in events):
            deadline.set()
            break
        deadline.wait(0.05)
    assert deadline.is_set()


# -- the bundle a release carries beside the engine: Setup installs it all without the network ---------


def make_tar(files):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as bundle:
        for name, content in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            bundle.addfile(info, io.BytesIO(content))
    return buffer.getvalue()


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def bundled_component(bundle, payload, name="tool", version="1.0", archive_name=None, **extra):
    archive = archive_name or f"{name}-{version}.zip"
    (bundle / archive).write_bytes(payload)
    return Component(
        id=extra.pop("id", name),
        label=extra.pop("label", name.title()),
        version=version,
        url="http://127.0.0.1:9/never-fetched.zip",  # nothing listens there: a download would fail
        sha256=sha(payload),
        size=len(payload),
        binary=extra.pop("binary", "tool.exe"),
        **extra,
    )


def test_a_bundled_archive_is_unpacked_without_any_download(tmp_path):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    payload = make_zip()
    c = bundled_component(bundle, payload)
    root = tmp_path / "root"
    events = []
    setup = Setup(root, (c,), bundle=bundle)
    results = setup.install(["tool"], events.append)
    assert results == [{"id": "tool", "ok": True}]
    assert (root / "tools" / "tool" / "tool.exe").read_bytes() == TOOL
    assert not (root / "downloads").exists()  # nothing was fetched
    assert (bundle / "tool-1.0.zip").is_file()  # the installer's own copy stays where it is
    assert any(str(e.get("text", "")).startswith(("Reading", "Unpacking")) for e in events)
    assert setup.status()["ready"] is True


def test_a_bundled_companion_archive_is_unpacked_too(tmp_path):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    payload = make_zip(folder="bin")
    c = bundled_component(bundle, payload, binary="bin/tool.exe")
    extra_payload = make_zip(name="cudart64_12.dll", content=b"dll")
    (bundle / "tool-1.0-extra0.zip").write_bytes(extra_payload)
    c = Component(c.id, c.label, c.version, url=c.url, sha256=c.sha256, size=c.size, binary=c.binary,
                  extra=((c.url, sha(extra_payload), len(extra_payload)),))
    root = tmp_path / "root"
    results = Setup(root, (c,), bundle=bundle).install(["tool"])
    assert results == [{"id": "tool", "ok": True}]
    assert (root / "tools" / "tool" / "bin" / "tool.exe").read_bytes() == TOOL
    assert (root / "tools" / "tool" / "cudart64_12.dll").read_bytes() == b"dll"
    assert not (root / "downloads").exists()


def test_a_bundled_archive_that_is_not_the_pinned_file_is_refused(tmp_path):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    c = bundled_component(bundle, make_zip())
    c = Component(c.id, c.label, c.version, url=c.url, sha256="f" * 64, size=c.size, binary=c.binary)
    root = tmp_path / "root"
    results = Setup(root, (c,), bundle=bundle).install(["tool"])
    assert results[0]["ok"] is False
    assert "not the pinned file" in results[0]["error"]
    assert not (root / "tools" / "tool").exists()


def test_the_bundled_python_and_wheelhouse_make_the_venv_offline(tmp_path, monkeypatch):
    import jevdive

    bundle = tmp_path / "bundle"
    bundle.mkdir()
    uv_payload = make_zip(name="uv.exe", content=b"uv", folder="")
    uv = bundled_component(bundle, uv_payload, name="uv", version="0.1.0", id="uv", binary="uv.exe")
    py = make_tar({
        "python/python.exe": b"py",
        "python/DLLs/x.dll": b"dll",
        "python/Lib/venv/scripts/nt/python.exe": b"venv helper stub",  # must not be picked
    })
    (bundle / PYTHON_ARCHIVE).write_bytes(py)
    monkeypatch.setattr(setup_py, "PYTHON_SHA256", sha(py))
    wheels = bundle / WHEELHOUSE
    wheels.mkdir()
    (wheels / f"jevdive-{__version__}-py3-none-any.whl").write_bytes(b"w")
    venv = Component("venv", "Python environment", __version__, kind="venv", needs=("uv",))

    root = tmp_path / "root"
    runner = FakeRunner()
    setup = Setup(root, (uv, venv), runner=runner, bundle=bundle)
    results = setup.install(["venv"])
    assert all(r["ok"] for r in results), results
    python_exe = str(root / "python" / "python" / "python.exe")
    assert Path(python_exe).is_file()  # unpacked from the bundled archive
    create, engine = runner.calls
    assert create == [str(root / "tools" / "uv" / "uv.exe"), "venv", str(root / "venv"), "--python", python_exe]
    assert engine[:4] == [create[0], "pip", "install", "--python"]
    assert "--offline" in engine and "--no-index" in engine
    assert engine[engine.index("--find-links") + 1] == str(wheels)
    assert engine[-1] == f"jevdive[typesafe,speak]=={__version__}"


def test_an_explicit_bundle_is_an_installed_copy_not_a_checkout(tmp_path):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    wheels = bundle / WHEELHOUSE
    wheels.mkdir()
    (wheels / f"jevdive-{__version__}-py3-none-any.whl").write_bytes(b"w")
    target = Setup(tmp_path / "root", (), bundle=bundle)._engine_target()
    assert target[0] == "--offline"
    assert target[-1] == f"jevdive[typesafe,speak]=={__version__}"


def test_without_a_bundle_a_checkout_still_installs_itself_editable(tmp_path):
    target = Setup(tmp_path / "root", ())._engine_target()
    assert target[0] == "-e"


# -- the Kev runtime: Python 3.13, PyTorch CUDA, kev --------------------------------------------


def test_the_manifest_pins_python_313_and_a_cuda_torch_wheel_for_kev():
    by_id = {c.id: c for c in MANIFEST}
    assert by_id["kev-python"].kind == "kev-python" and by_id["kev-python"].version == "3.13"
    assert by_id["kev-python"].needs == ("uv",)
    torch = by_id["torch"]
    assert torch.kind == "torch" and torch.needs == ("kev-python",)
    assert "cu128" in torch.url and "cp313-cp313-win_amd64" in torch.url
    assert len(torch.sha256) == 64 and torch.size == 3461390892
    assert by_id["kev"].kind == "kev" and by_id["kev"].needs == ("torch",)
    assert "/jaredpalmer/kev" in KEV_TARGET


def a_uv_on_path(monkeypatch, tmp_path):
    """uv is only needed to build the engine venv; CI runners have no uv, so stand one in."""
    uv = tmp_path / ("uv.exe" if sys.platform == "win32" else "uv")
    uv.write_text("")
    monkeypatch.setattr(setup_py.shutil, "which", lambda name, *a, **k: str(uv) if name == "uv" else None)
    return uv


def test_installing_the_kev_runtime_builds_one_python_313_environment(tmp_path, monkeypatch):
    a_uv_on_path(monkeypatch, tmp_path)
    wheel_name = "torch-2.8.0+cu128-cp313-cp313-win_amd64.whl"
    c = Component("torch", "PyTorch (CUDA)", "2.8.0+cu128", url=f"https://example.test/{wheel_name.replace('+', '%2B')}", sha256="ab" * 32, size=4, kind="torch")
    root = tmp_path / "root"
    python = root / "kev" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    python.parent.mkdir(parents=True)
    python.write_text("")
    downloads = root / "downloads"
    downloads.mkdir(parents=True)
    (downloads / wheel_name).write_bytes(b"whee")  # already downloaded: size matches
    runner = FakeRunner()
    setup = Setup(root, (c,), runner=runner)
    assert setup.folder(c) == root / "kev"
    assert setup.disk_bytes(c) == 0  # the python-kev row counts the folder
    results = setup.install(["torch"])
    assert results == [{"id": "torch", "ok": True}], results
    install = runner.calls[0]
    assert install[1:4] == ["pip", "install", "--python"] and install[4] == str(python)
    assert install[-1] == str(downloads / wheel_name)
    assert runner.calls[1][0] == str(python) and "torch.version.cuda" in runner.calls[1][-1]
    assert not (downloads / wheel_name).exists()  # the 3.5 GB wheel is not kept


def test_torch_needs_the_kev_runtime_first(tmp_path):
    c = Component("torch", "PyTorch (CUDA)", "2.8.0+cu128", url="https://example.test/x.whl", sha256="ab" * 32, size=1, kind="torch")
    setup = Setup(tmp_path / "root", (c,), runner=FakeRunner())
    results = setup.install(["torch"])
    assert results[0]["ok"] is False and "Kev runtime" in results[0]["error"]


def test_installing_kev_shells_out_to_uv_and_checks_the_import(tmp_path, monkeypatch):
    a_uv_on_path(monkeypatch, tmp_path)
    c = Component("kev", "Kev (local decision model)", "0.1.0", kind="kev")
    root = tmp_path / "root"
    python = root / "kev" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    python.parent.mkdir(parents=True)
    python.write_text("")
    runner = FakeRunner()
    setup = Setup(root, (c,), runner=runner)
    assert setup.install(["kev"]) == [{"id": "kev", "ok": True}]
    install, check = runner.calls
    assert install[1:4] == ["pip", "install", "--python"] and install[-1] == KEV_TARGET
    assert "kev" in check[-1] and check[0] == str(python)
