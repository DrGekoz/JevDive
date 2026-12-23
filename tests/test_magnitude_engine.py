"""The bundled Magnitude engine: Setup installs it, JevDive starts and stops it."""

import io
import json
import subprocess
import tarfile

import pytest

from jevdive import magnitude
from jevdive.setup import MANIFEST, Component, Setup

from test_setup import FileServer


class FakeProc:
    def __init__(self, code=None):
        self.returncode = code
        self.terminated = False
        self.killed = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = 0

    def wait(self, timeout=None):
        return self.returncode

    def kill(self):
        self.killed = True
        self.returncode = -9


def make_targz(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as bundle:
        for name, content in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            bundle.addfile(info, io.BytesIO(content))
    return buffer.getvalue()


def fake_install(tmp_path, monkeypatch):
    tools = tmp_path / "tools" / "magnitude-inference"
    (tools / "bin").mkdir(parents=True)
    exe = tools / "bin" / "magnitude-inference.exe"
    exe.write_bytes(b"MZ engine")
    (tools / "installation.json").write_text("{}", encoding="utf-8")
    component = next(c for c in MANIFEST if c.id == "magnitude-inference")
    record = {"installed": {"magnitude-inference": {"version": component.version, "sha256": component.sha256}}}
    (tmp_path / "setup.json").write_text(json.dumps(record), encoding="utf-8")
    monkeypatch.setenv("JEVDIVE_DATA", str(tmp_path))
    return exe, tools


def test_the_manifest_pins_magnitude_s_own_engine_binary():
    component = next(c for c in MANIFEST if c.id == "magnitude-inference")
    assert component.url.endswith("magnitude-icn-base-windows-x64-msvc.tar.gz")
    assert "%40magnitudedev%2Fcli%400.3.48" in component.url  # the @magnitudedev/cli@0.3.48 release tag
    assert component.sha256 == "4ad9ab89d5bb63d95a1c87fa7ca1104d22d3f5d42589edf010bc39d4c622c9bd"
    assert component.size == 189009265
    assert component.binary == "bin/magnitude-inference.exe"


def test_installing_the_engine_unpacks_the_tar_gz_into_its_own_folder(tmp_path):
    server = FileServer()
    try:
        archive = make_targz(
            {
                "4ad9ab89/bin/magnitude-inference.exe": b"MZ engine",
                "4ad9ab89/runtime/nvrtc64_120_0.dll": b"MZ nvrtc",
                "4ad9ab89/installation.json": b"{}",
            }
        )
        server.files["/engine.tar.gz"] = archive
        component = Component(
            "magnitude-inference",
            "Magnitude inference engine",
            "test",
            url=server.url("/engine.tar.gz"),
            sha256=__import__("hashlib").sha256(archive).hexdigest(),
            size=len(archive),
            binary="bin/magnitude-inference.exe",
        )
        result = Setup(tmp_path, manifest=[component]).install(["magnitude-inference"])[0]
        assert result["ok"] is True
        folder = tmp_path / "tools" / "magnitude-inference"
        assert (folder / "bin" / "magnitude-inference.exe").exists()
        assert (folder / "runtime" / "nvrtc64_120_0.dll").exists()
        assert (folder / "installation.json").exists()
    finally:
        server.close()


def test_engine_paths_come_from_setup(tmp_path, monkeypatch):
    exe, tools = fake_install(tmp_path, monkeypatch)
    assert magnitude.engine_exe() == exe
    assert magnitude.engine_folder() == tools
    assert magnitude.installation_file() == tools / "installation.json"


def test_engine_paths_are_none_when_not_installed(tmp_path, monkeypatch):
    monkeypatch.setenv("JEVDIVE_DATA", str(tmp_path))
    assert magnitude.engine_exe() is None and magnitude.installation_file() is None


def test_start_engine_launches_with_its_own_dirs(tmp_path, monkeypatch):
    exe, tools = fake_install(tmp_path, monkeypatch)
    launched = {}

    def fake_popen(args, **kwargs):
        launched["args"] = args
        launched["kwargs"] = kwargs
        return FakeProc()

    monkeypatch.setattr(magnitude.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(magnitude, "health", lambda port=10101, timeout=2.0: {"instanceId": "jevdive"})
    proc = magnitude.start_engine(10102)
    args = launched["args"]
    assert args[0] == str(exe)
    assert args[1] == "serve" and args[args.index("--installation") + 1] == str(tools / "installation.json")
    assert args[args.index("--bind") + 1] == "127.0.0.1:10102"
    assert args[args.index("--instance-id") + 1] == "jevdive"
    assert args[args.index("--model-store") + 1] == str(tmp_path / "magnitude" / "models")
    assert args[args.index("--cache-root") + 1] == str(tmp_path / "magnitude" / "cache")
    assert proc.returncode is None


def test_start_engine_reports_an_early_exit(tmp_path, monkeypatch):
    fake_install(tmp_path, monkeypatch)
    monkeypatch.setattr(magnitude.subprocess, "Popen", lambda args, **kwargs: FakeProc(code=1))
    monkeypatch.setattr(magnitude, "health", lambda port=10101, timeout=2.0: None)
    with pytest.raises(magnitude.MagnitudeError) as caught:
        magnitude.start_engine(10102, timeout=1)
    assert "exited during start-up" in str(caught.value)


def test_stop_engine_terminates_a_running_child():
    proc = FakeProc()
    magnitude.stop_engine(proc)
    assert proc.terminated is True


def test_engine_kind_tells_the_bundled_engine_from_magnitude_s_service():
    assert magnitude.engine_kind({"instanceId": "jevdive"}) == "bundled"
    assert magnitude.engine_kind({"service": "magnitude-acn", "version": "0.3.48"}) == "magnitude-service"
    assert magnitude.engine_kind(None) == ""


def test_ensure_engine_reuses_an_inference_engine_already_answering(monkeypatch):
    monkeypatch.setattr(magnitude, "health", lambda port=10101, timeout=2.0: {"instanceId": "jevdive"})
    kind, proc = magnitude.ensure_engine(10101)
    assert kind == "already running (bundled)" and proc is None
    monkeypatch.setattr(magnitude, "health", lambda port=10101, timeout=2.0: {"instanceId": "someone-elses-cli-engine"})
    kind, proc = magnitude.ensure_engine(10101)
    assert kind == "already running (bundled-other)" and proc is None


def test_ensure_engine_never_adopts_magnitude_s_own_service(monkeypatch):
    # magnitude-acn answers /health but has no /api/v1/local-models, so reusing it would break the panel
    monkeypatch.setattr(magnitude, "health", lambda port=10101, timeout=2.0: {"service": "magnitude-acn"})
    started = []
    monkeypatch.setattr(magnitude, "start_engine", lambda port, **kwargs: started.append(port))
    with pytest.raises(magnitude.MagnitudeError, match="magnitude-service"):
        magnitude.ensure_engine(10101)
    assert started == []


def test_ensure_engine_starts_ours_when_nothing_answers(monkeypatch):
    monkeypatch.setattr(magnitude, "health", lambda port=10101, timeout=2.0: None)
    started = FakeProc()
    monkeypatch.setattr(magnitude, "start_engine", lambda port, **kwargs: started)
    kind, proc = magnitude.ensure_engine(10101)
    assert kind == "started" and proc is started


def test_stop_service_only_kills_the_magnitude_engine(monkeypatch):
    monkeypatch.setattr(magnitude, "service_pid", lambda port: 4242)
    monkeypatch.setattr(magnitude, "_image_of", lambda pid: "chrome.exe")
    with pytest.raises(magnitude.MagnitudeError) as caught:
        magnitude.stop_service(10101)
    assert "chrome.exe" in str(caught.value)


def test_stop_service_kills_our_engine_and_waits_for_the_port(monkeypatch):
    calls = []
    monkeypatch.setattr(magnitude, "service_pid", lambda port: 4242)
    monkeypatch.setattr(magnitude, "_image_of", lambda pid: "magnitude-inference.exe")
    monkeypatch.setattr(magnitude.subprocess, "run", lambda args, **kwargs: calls.append(args))
    monkeypatch.setattr(magnitude, "health", lambda port=10101, timeout=2.0: None)
    assert magnitude.stop_service(10101) is True
    assert calls[0][:3] == ["taskkill", "/PID", "4242"]


def test_installing_the_engine_writes_its_installation_declaration(tmp_path):
    server = FileServer()
    try:
        archive = make_targz({"4ad9ab89/bin/magnitude-inference.exe": b"MZ engine"})
        server.files["/engine.tar.gz"] = archive
        component = Component(
            "magnitude-inference",
            "Magnitude inference engine",
            "test",
            url=server.url("/engine.tar.gz"),
            sha256=__import__("hashlib").sha256(archive).hexdigest(),
            size=len(archive),
            binary="bin/magnitude-inference.exe",
            files=(("installation.json", '{"nativeBuild":"x","schemaVersion":1}'),),
        )
        assert Setup(tmp_path, manifest=[component]).install(["magnitude-inference"])[0]["ok"] is True
        declaration = json.loads((tmp_path / "tools" / "magnitude-inference" / "installation.json").read_text())
        assert declaration == {"nativeBuild": "x", "schemaVersion": 1}
    finally:
        server.close()
