"""The local decision-model server supervisor (Kev servers)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from jevdive import gpu
from jevdive.kev_servers import DEFAULT_MODELS, KevSupervisor, LocalDecisionModel

from conftest import build_gguf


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


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def make_supervisor(tmp_path, monkeypatch, *, health=True, vram_free=99999, procs=None):
    """A supervisor whose llama-server is stubbed and whose processes are fakes."""
    monkeypatch.setattr(gpu, "require_llama_server", lambda exe=None: Path("C:/tools/llama-server.exe"))
    launched = []
    procs = procs if procs is not None else []

    def popen(argv, **kwargs):
        launched.append(argv)
        proc = FakeProc()
        procs.append(proc)
        return proc

    clock = Clock()
    calls = {"health": []}
    health_fn = health if callable(health) else (lambda port: (calls["health"].append(port), health)[1])
    supervisor = KevSupervisor(
        models_dir=tmp_path,
        health=health_fn,
        popen=popen,
        sleep=clock.sleep,
        clock=clock,
        vram_free_mb=lambda: vram_free if not callable(vram_free) else vram_free(),
        start_timeout=10,
        vram_wait=3,
    )
    return supervisor, launched, procs, clock


def gguf(tmp_path, name="kev-4b-artemis-q4_k_m.gguf") -> Path:
    path = tmp_path / name
    path.write_bytes(build_gguf())
    return path


def test_the_default_models_cover_the_kev_family():
    ids = [m.id for m in DEFAULT_MODELS]
    assert ids == ["kev-4b", "kev-9b", "kev-27b", "kev-0.8b", "cua-s1"]
    kev4b = next(m for m in DEFAULT_MODELS if m.id == "kev-4b")
    assert (kev4b.kind, kev4b.port, kev4b.context, kev4b.batch, kev4b.ubatch) == ("llama", 8010, 8192, 4096, 4096)


def test_starting_kev_4b_uses_the_cuda_llama_server_and_its_flags(tmp_path, monkeypatch):
    gguf(tmp_path)
    args_seen = {}

    def llama_args(model, **kwargs):
        args_seen.update(model=str(model), **kwargs)
        return ["-m", str(model), "--port", str(kwargs["port"])]

    monkeypatch.setattr(gpu, "llama_args", llama_args)
    supervisor, launched, procs, _clock = make_supervisor(tmp_path, monkeypatch)
    status = supervisor.start("kev-4b")
    assert status["state"] == "running" and status["model"] == "kev-4b" and status["port"] == 8010
    assert launched[0][0] == str(Path("C:/tools/llama-server.exe"))
    assert args_seen["context"] == 8192 and args_seen["batch"] == 4096 and args_seen["ubatch"] == 4096
    assert args_seen["port"] == 8010 and args_seen["model"].endswith("kev-4b-artemis-q4_k_m.gguf")
    assert args_seen["draft"] is None and args_seen["spec_type"] is None
    assert supervisor.provider() == {"name": "kev", "base_url": "http://127.0.0.1:8010", "model": "kev-4b"}


def test_starting_waits_for_health_before_it_says_running(tmp_path, monkeypatch):
    gguf(tmp_path)
    states = []
    answers = [False, False, True]
    supervisor, _launched, _procs, _clock = make_supervisor(tmp_path, monkeypatch, health=lambda port: answers.pop(0))
    supervisor.on_state = lambda state: states.append(state["state"])
    supervisor.start("kev-4b")
    assert states == ["starting", "running"]


def test_a_model_file_that_is_not_downloaded_is_refused(tmp_path, monkeypatch):
    supervisor, launched, _procs, _clock = make_supervisor(tmp_path, monkeypatch)
    with pytest.raises(ValueError) as caught:
        supervisor.start("kev-4b")
    assert "not downloaded yet" in str(caught.value) and launched == []


def test_a_server_that_never_answers_is_stopped_and_marked_unhealthy(tmp_path, monkeypatch):
    gguf(tmp_path)
    supervisor, _launched, procs, _clock = make_supervisor(tmp_path, monkeypatch, health=False)
    with pytest.raises(RuntimeError):
        supervisor.start("kev-4b")
    assert procs[0].terminated is True and supervisor.status()["state"] == "unhealthy"


def test_switching_to_kev_0_8b_stops_llama_server_first(tmp_path, monkeypatch):
    gguf(tmp_path)
    supervisor, launched, procs, _clock = make_supervisor(tmp_path, monkeypatch)
    supervisor.start("kev-4b")
    status = supervisor.select("kev-0.8b")
    assert procs[0].terminated is True  # the llama-server is gone
    assert status["model"] == "kev-0.8b" and status["port"] == 8010 and status["state"] == "running"
    assert launched[1][:3] == [sys.executable, "-m", "kev.serve"] and "--port" in launched[1] and "8010" in launched[1]
    assert supervisor.provider()["base_url"] == "http://127.0.0.1:8010"


def test_switching_waits_for_the_old_server_s_vram_to_come_back(tmp_path, monkeypatch):
    gguf(tmp_path)
    free = [200, 200, 99999]
    supervisor, _launched, _procs, clock = make_supervisor(tmp_path, monkeypatch, vram_free=lambda: free.pop(0) if len(free) > 1 else free[0])
    supervisor.start("kev-4b")
    before = clock.now
    supervisor.select("kev-0.8b")
    assert clock.now > before  # it slept until VRAM was free


def test_selecting_the_running_model_again_does_not_restart_it(tmp_path, monkeypatch):
    gguf(tmp_path)
    supervisor, launched, procs, _clock = make_supervisor(tmp_path, monkeypatch)
    supervisor.start("kev-4b")
    status = supervisor.select("kev-4b")
    assert status["state"] == "running" and len(launched) == 1 and procs[0].terminated is False


def test_a_crash_is_restarted_once_then_the_provider_goes_unhealthy(tmp_path, monkeypatch):
    gguf(tmp_path)
    supervisor, launched, procs, _clock = make_supervisor(tmp_path, monkeypatch)
    supervisor.models = tuple(m for m in supervisor.models if m.id == "kev-4b")  # no small model to fall back to
    supervisor.start("kev-4b")
    procs[0].returncode = 1  # the server died
    after_restart = supervisor.check()
    assert after_restart["state"] == "running" and after_restart["restarts"] == 1 and len(launched) == 2
    procs[1].returncode = 1  # it died again
    unhealthy = supervisor.check()
    assert unhealthy["state"] == "unhealthy" and "again" in unhealthy["error"]
    assert supervisor.provider() is None  # so the fallback chain moves on
    assert len(launched) == 2  # no second restart


def test_a_server_with_no_small_model_to_fall_back_to_goes_unhealthy(tmp_path, monkeypatch):
    gguf(tmp_path)
    supervisor, launched, procs, _clock = make_supervisor(tmp_path, monkeypatch)
    supervisor.models = tuple(m for m in supervisor.models if m.id == "kev-4b")
    supervisor.start("kev-4b")
    procs[0].returncode = 1
    supervisor.check()
    procs[1].returncode = 1
    status = supervisor.check()
    assert status["state"] == "unhealthy" and len(launched) == 2


def test_a_server_that_crashes_twice_falls_back_to_kev_0_8b(tmp_path, monkeypatch):
    gguf(tmp_path)
    supervisor, launched, procs, _clock = make_supervisor(tmp_path, monkeypatch)
    supervisor.start("kev-4b")
    procs[0].returncode = 1
    supervisor.check()
    procs[1].returncode = 1
    small = supervisor.check()
    assert small["state"] == "running" and small["model"] == "kev-0.8b" and small["restarts"] == 0
    assert "kev.serve" in " ".join(launched[-1]) and "fell back to Kev-0.8B" in small["error"]
    assert supervisor.provider()["model"] == "kev-0.8b"
    procs[2].returncode = 1  # the small model gets its own single restart
    assert supervisor.check()["state"] == "running"
    procs[3].returncode = 1
    dead = supervisor.check()
    assert dead["state"] == "unhealthy" and "marked unhealthy" in dead["error"]


def test_an_explicit_start_after_unhealthy_gets_a_new_restart_budget(tmp_path, monkeypatch):
    gguf(tmp_path)
    supervisor, _launched, procs, _clock = make_supervisor(tmp_path, monkeypatch)
    supervisor.models = tuple(m for m in supervisor.models if m.id == "kev-4b")
    supervisor.start("kev-4b")
    procs[0].returncode = 1
    supervisor.check()
    procs[1].returncode = 1
    supervisor.check()
    assert supervisor.status()["state"] == "unhealthy"
    supervisor.start("kev-4b")
    assert supervisor.status()["state"] == "running" and supervisor.status()["restarts"] == 0


def test_stop_terminates_the_server_and_reports_stopped(tmp_path, monkeypatch):
    gguf(tmp_path)
    supervisor, _launched, procs, _clock = make_supervisor(tmp_path, monkeypatch)
    supervisor.start("kev-4b")
    status = supervisor.stop()
    assert procs[0].terminated is True
    assert status["state"] == "stopped" and status["port"] == 0 and supervisor.provider() is None


def test_shutdown_stops_a_running_server(tmp_path, monkeypatch):
    gguf(tmp_path)
    supervisor, _launched, procs, _clock = make_supervisor(tmp_path, monkeypatch)
    supervisor.start("kev-4b")
    supervisor.shutdown()
    assert procs[0].terminated is True and supervisor.status()["state"] == "stopped"


def test_cua_s1_runs_its_own_command_with_the_model_and_port(tmp_path, monkeypatch):
    supervisor, launched, _procs, _clock = make_supervisor(tmp_path, monkeypatch)
    model = tmp_path / "cua-s1-4b.gguf"
    model.write_bytes(build_gguf())
    status = supervisor.select("cua-s1", path=model)
    assert status["state"] == "running" and status["port"] == 8012
    assert launched[0] == ["cua_s1", "serve", "--model", str(model), "--port", "8012"]


def test_a_llama_server_with_a_drafter_passes_the_speculation_flags(tmp_path, monkeypatch):
    gguf(tmp_path)
    drafter = tmp_path / "kev-4b-drafter.gguf"
    drafter.write_bytes(build_gguf())
    args_seen = {}

    def llama_args(model, **kwargs):
        args_seen.update(kwargs)
        return ["-m", str(model)]

    monkeypatch.setattr(gpu, "llama_args", llama_args)
    monkeypatch.setattr(gpu, "require_llama_server", lambda exe=None: Path("C:/tools/llama-server.exe"))
    spec = LocalDecisionModel("kev-4b-draft", "Kev-4B with drafter", "llama", "kev-4b-artemis-q4_k_m.gguf", draft=str(drafter), spec_type="dflash")
    clock = Clock()
    supervisor = KevSupervisor(models=[spec], models_dir=tmp_path, health=lambda port: True, popen=lambda argv, **kw: FakeProc(), sleep=clock.sleep, clock=clock, vram_free_mb=lambda: 99999)
    supervisor.start("kev-4b-draft")
    assert args_seen["draft"] == str(drafter) and args_seen["spec_type"] == "dflash"


def test_an_unknown_model_is_refused():
    with pytest.raises(ValueError):
        KevSupervisor().select("kev-99b")


def test_kev_0_8b_passes_its_hub_run_and_the_configured_python(tmp_path, monkeypatch):
    supervisor, launched, _procs, _clock = make_supervisor(tmp_path, monkeypatch)
    supervisor.python = "C:/kev/.venv/Scripts/python.exe"
    status = supervisor.select("kev-0.8b")
    assert status["state"] == "running" and status["model"] == "kev-0.8b"
    assert launched[0] == [
        "C:/kev/.venv/Scripts/python.exe",
        "-m",
        "kev.serve",
        "--run",
        "jaredpalmer/kev-0.8b",
        "--port",
        "8010",
    ]


def test_kev_serve_is_watched_on_v1_models_and_a_llama_server_on_health(tmp_path, monkeypatch):
    from jevdive import kev_servers

    assert kev_servers.health_path("kev-serve") == "/v1/models" and kev_servers.health_path("llama") == "/health"
    seen = []
    monkeypatch.setattr(kev_servers, "_http_health", lambda port, path="/health", timeout=2.0: (seen.append(path), True)[1])
    monkeypatch.setattr(gpu, "require_llama_server", lambda exe=None: Path("C:/tools/llama-server.exe"))
    monkeypatch.setattr(gpu, "llama_args", lambda model, **kwargs: ["-m", str(model)])
    gguf(tmp_path)
    clock = Clock()
    supervisor = KevSupervisor(
        models_dir=tmp_path,
        popen=lambda argv, **kwargs: FakeProc(),
        sleep=clock.sleep,
        clock=clock,
        vram_free_mb=lambda: 99999,
    )
    supervisor.start("kev-4b")
    supervisor.select("kev-0.8b")
    assert seen == ["/health", "/v1/models"]


def test_a_cut_short_model_file_is_refused_before_llama_server_starts(tmp_path, monkeypatch):
    (tmp_path / "kev-4b-artemis-q4_k_m.gguf").write_bytes(
        build_gguf(("token_embd.weight", (256, 32), 12), truncate=4096)
    )
    supervisor, launched, _procs, _clock = make_supervisor(tmp_path, monkeypatch)
    with pytest.raises(ValueError) as caught:
        supervisor.start("kev-4b")
    assert "is cut short" in str(caught.value) and "MB missing" in str(caught.value)
    assert launched == []  # nothing was started against a broken file


def test_a_model_file_that_is_not_a_gguf_is_refused(tmp_path, monkeypatch):
    (tmp_path / "kev-4b-artemis-q4_k_m.gguf").write_bytes(b"<!doctype html><html>rate limited</html>")
    supervisor, launched, _procs, _clock = make_supervisor(tmp_path, monkeypatch)
    with pytest.raises(ValueError) as caught:
        supervisor.start("kev-4b")
    assert "is not a GGUF file" in str(caught.value) and launched == []


def test_a_cut_short_drafter_is_refused_too(tmp_path, monkeypatch):
    gguf(tmp_path)
    drafter = tmp_path / "kev-4b-drafter.gguf"
    drafter.write_bytes(build_gguf(("draft.blk.0", (256,), 14), truncate=512))
    spec = LocalDecisionModel("kev-4b-draft", "Kev-4B with drafter", "llama", "kev-4b-artemis-q4_k_m.gguf", draft=str(drafter), spec_type="dflash")
    clock = Clock()
    launched = []
    supervisor = KevSupervisor(
        models=[spec],
        models_dir=tmp_path,
        health=lambda port: True,
        popen=lambda argv, **kwargs: launched.append(argv) or FakeProc(),
        sleep=clock.sleep,
        clock=clock,
        vram_free_mb=lambda: 99999,
    )
    with pytest.raises(ValueError) as caught:
        supervisor.start("kev-4b-draft")
    assert "the drafter" in str(caught.value) and launched == []
