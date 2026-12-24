"""The jevdive-stt sidecar and the engine's stt.* handlers, without a microphone or a real process."""

import json
import queue
import subprocess
import threading
import time

import pytest

from pathlib import Path

import struct

from jevdive import stt_catalog, stt_hf, stt_sidecar
from jevdive.config import Config, load_config
from jevdive.engine import Engine


class FakeStdin:
    def __init__(self, sink):
        self.sink = sink
        self.closed = False

    def write(self, text):
        self.sink.append(text)

    def flush(self):
        pass

    def close(self):
        self.closed = True


class FakePopen:
    """Stands in for one jevdive-stt process: scripted stdout/stderr lines and stdin recording."""

    def __init__(self, argv, stdout=(), stderr=(), hang=False, code=0, **_kwargs):
        self.argv = list(argv)
        self.written: list[str] = []
        self.stdin = FakeStdin(self.written)
        self.stdout = iter(list(stdout))
        self.stderr = iter(list(stderr))
        self.hang = hang
        self.code = code
        self.killed = False
        self.returncode = None

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        if self.hang:
            raise subprocess.TimeoutExpired(self.argv, timeout or 0)
        self.returncode = self.code
        return self.code

    def kill(self):
        self.killed = True
        self.returncode = -9


def sidecar_with(monkeypatch, stdout=(), stderr=(), hang=False, code=0, on_event=None):
    proc = FakePopen([], stdout=stdout, stderr=stderr, hang=hang, code=code)
    monkeypatch.setattr(stt_sidecar.subprocess, "Popen", lambda argv, **kw: proc)
    seen = on_event or []
    sidecar = stt_sidecar.Sidecar("parakeet-unified-en-0.6b", on_event=seen.append, binary_path="C:/fake/jevdive-stt.exe")
    return sidecar, proc, seen


# -- the sidecar -----------------------------------------------------------------


def test_argv_is_the_stream_jsonl_protocol_with_the_model():
    sidecar = stt_sidecar.Sidecar("parakeet-unified-en-0.6b", binary_path="C:/fake/jevdive-stt.exe")
    argv = sidecar.argv()
    assert Path(argv[0]).name == "jevdive-stt.exe"
    assert argv[1:] == ["--stream-jsonl", "--model", "parakeet-unified-en-0.6b"]


def test_events_are_read_and_a_command_reaches_stdin(monkeypatch):
    lines = [
        json.dumps({"type": "partial", "text": "Jev", "model": "parakeet-unified-en-0.6b", "t": 1.2}),
        json.dumps({"type": "final", "text": "Jev, what time is it?", "model": "parakeet-unified-en-0.6b", "t": 2.4}),
        "not json at all",
    ]
    sidecar, proc, seen = sidecar_with(monkeypatch, stdout=lines)
    sidecar.start()
    assert sidecar.running() is True
    for _ in range(200):  # the reader thread is a daemon; give it a moment
        if len(seen) == 2:
            break
        time.sleep(0.01)
    assert [event["type"] for event in seen] == ["partial", "final"]
    assert sidecar.send("stop") is True
    assert proc.written == ["stop\n"]


def test_select_model_updates_the_model_and_sends_the_line(monkeypatch):
    sidecar, proc, _seen = sidecar_with(monkeypatch)
    sidecar.start()
    assert sidecar.select_model("whisper-medium") is True
    assert proc.written == ["select-model whisper-medium\n"]
    assert sidecar.model == "whisper-medium"


def test_a_command_with_no_process_returns_false(monkeypatch):
    sidecar = stt_sidecar.Sidecar("x", binary_path="C:/fake/jevdive-stt.exe")
    assert sidecar.running() is False
    assert sidecar.send("stop") is False
    assert sidecar.select_model("whisper-medium") is False


def test_stop_asks_on_stdin_and_kills_only_a_process_that_hangs(monkeypatch):
    sidecar, proc, _seen = sidecar_with(monkeypatch)
    sidecar.start()
    sidecar.stop(timeout=0.01)
    assert proc.written == ["stop\n"] and proc.stdin.closed is True and proc.killed is False
    assert sidecar.running() is False

    hanging, proc2, _ = sidecar_with(monkeypatch, hang=True)
    hanging.start()
    hanging.stop(timeout=0.01)
    assert proc2.killed is True


def test_stderr_is_drained_and_a_dead_sidecar_reports_its_last_line(monkeypatch):
    stderr = ["[jevdive-stt INFO] loading parakeet", "[jevdive-stt INFO] model loaded", "fatal: no such model 'x'"]
    sidecar, proc, _seen = sidecar_with(monkeypatch, stderr=stderr, code=3)
    sidecar.start()
    proc.returncode = 3  # it has exited
    for _ in range(200):
        if len(sidecar.stderr_tail) == len(stderr):
            break
        time.sleep(0.01)
    assert list(sidecar.stderr_tail) == stderr
    status = sidecar.status()
    assert status["running"] is False and status["exit_code"] == 3
    assert status["error"] == "fatal: no such model 'x'"


def test_a_clean_exit_has_no_error(monkeypatch):
    sidecar, proc, _seen = sidecar_with(monkeypatch, code=0)
    sidecar.start()
    proc.returncode = 0
    assert sidecar.status()["error"] == ""


# -- the engine's stt handlers ----------------------------------------------------


class FakeSidecar:
    instances: list["FakeSidecar"] = []

    def __init__(self, model, *, on_event=None, binary_path=None, extra_args=()):
        self.model = model
        self.on_event = on_event or (lambda event: None)
        self.binary_path = binary_path
        self.extra_args = tuple(extra_args)
        self.started = False
        self.stopped = False
        self.selected: list[str] = []
        self._running = False
        FakeSidecar.instances.append(self)

    def start(self):
        self.started = self._running = True
        return self

    def running(self):
        return self._running

    def select_model(self, model_id):
        self.selected.append(model_id)
        self.model = model_id
        return True

    def stop(self, timeout=5.0):
        self.stopped = True
        self._running = False

    def status(self):
        return {"installed": True, "running": self.running(), "model": self.model, "exit_code": None, "error": ""}


def engine_shell(tmp_path, **cfg):
    events = queue.Queue()
    saved = []
    config = Config(provider="openai", model="m", api_key="sk-test", stt_models_dir=str(tmp_path), **cfg)
    engine = Engine(config, events.put, lambda e: None, save=saved.append)
    return engine, events, saved


def call(engine, events, msg, timeout=5):
    msg = {"id": 1, **msg}
    engine.handle_line(json.dumps(msg))
    while True:
        event = events.get(timeout=timeout)
        if event.get("type") == "reply" and event.get("id") == msg["id"]:
            return event


def test_status_lists_the_models_on_disk(tmp_path, monkeypatch):
    (tmp_path / "parakeet-unified-en-0.6b-Q8_0.gguf").write_bytes(b"x")
    monkeypatch.setattr(stt_sidecar, "installed", lambda: True)
    engine, events, _ = engine_shell(tmp_path)
    result = call(engine, events, {"type": "stt.status"})["result"]
    assert result["running"] is False and result["selected"] == ""
    assert [model["id"] for model in result["models"]] == ["parakeet-unified-en-0.6b"]
    assert result["models"][0]["streaming"] is True


def test_start_needs_a_model_and_starts_the_sidecar(tmp_path, monkeypatch):
    monkeypatch.setattr(stt_sidecar, "Sidecar", FakeSidecar)
    FakeSidecar.instances.clear()
    engine, events, saved = engine_shell(tmp_path)
    assert call(engine, events, {"type": "stt.start"})["ok"] is False
    reply = call(engine, events, {"type": "stt.start", "model": "parakeet-unified-en-0.6b"})
    assert reply["ok"] is True and reply["result"]["running"] is True
    assert engine.cfg.stt_model == "parakeet-unified-en-0.6b" and saved[-1].stt_model == "parakeet-unified-en-0.6b"


def test_autostart_brings_the_sidecar_up_on_the_downloaded_model(tmp_path, monkeypatch):
    (tmp_path / "parakeet-unified-en-0.6b-Q8_0.gguf").write_bytes(b"x")
    monkeypatch.setattr(stt_sidecar, "Sidecar", FakeSidecar)
    FakeSidecar.instances.clear()
    engine, _events, _saved = engine_shell(tmp_path)
    result = engine.stt_autostart()
    assert result["running"] is True and result["model"] == "parakeet-unified-en-0.6b"
    assert engine.cfg.stt_model == "parakeet-unified-en-0.6b"
    again = engine.stt_autostart()  # already up: no second sidecar
    assert len(FakeSidecar.instances) == 1 and again["running"] is True


def test_the_sidecar_is_told_the_models_dir_the_engine_downloads_into(tmp_path, monkeypatch):
    (tmp_path / "parakeet-unified-en-0.6b-Q8_0.gguf").write_bytes(b"x")
    monkeypatch.setattr(stt_sidecar, "Sidecar", FakeSidecar)
    FakeSidecar.instances.clear()
    engine, _events, _saved = engine_shell(tmp_path)
    engine.stt_autostart()
    # jevdive-stt's own default is <localappdata>/JevDive/models/stt, not JevDiveData:
    # the engine always hands it the directory it downloads into
    assert FakeSidecar.instances[-1].extra_args == ("--models-dir", str(engine._stt_dir()))


def test_autostart_withnothing_downloaded_starts_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(stt_sidecar, "Sidecar", FakeSidecar)
    FakeSidecar.instances.clear()
    engine, _events, _saved = engine_shell(tmp_path)
    assert engine.stt_autostart()["running"] is False
    assert FakeSidecar.instances == []


def test_the_sidecar_is_the_ear_and_mute_only_silences_it(tmp_path, monkeypatch):
    monkeypatch.setattr(stt_sidecar, "Sidecar", FakeSidecar)
    FakeSidecar.instances.clear()
    engine, _events, _saved = engine_shell(tmp_path)
    engine.stt_start({"model": "parakeet-unified-en-0.6b"})
    sidecar = FakeSidecar.instances[-1]
    assert engine.listening() is True
    engine.voice_stop({"cancel": True})
    assert engine.listening() is False and sidecar.running() is True
    engine.voice_start({})
    assert engine.listening() is True


def test_start_stops_the_previous_sidecar_before_starting_another(tmp_path, monkeypatch):
    monkeypatch.setattr(stt_sidecar, "Sidecar", FakeSidecar)
    FakeSidecar.instances.clear()
    engine, events, _ = engine_shell(tmp_path)
    call(engine, events, {"type": "stt.start", "model": "parakeet-unified-en-0.6b"})
    call(engine, events, {"type": "stt.start", "model": "whisper-medium"})
    first, second = FakeSidecar.instances
    assert first.stopped is True and second.started is True and second.model == "whisper-medium"


def test_select_swaps_in_place_when_running_and_starts_when_not(tmp_path, monkeypatch):
    monkeypatch.setattr(stt_sidecar, "Sidecar", FakeSidecar)
    FakeSidecar.instances.clear()
    engine, events, saved = engine_shell(tmp_path)
    first = call(engine, events, {"type": "stt.select", "model": "parakeet-unified-en-0.6b"})  # not running yet
    assert first["ok"] is True and FakeSidecar.instances[0].started is True
    swap = call(engine, events, {"type": "stt.select", "model": "whisper-medium"})
    assert swap["result"] == {"selected": "whisper-medium", "sent": True}
    assert FakeSidecar.instances[0].selected == ["whisper-medium"]
    assert engine.cfg.stt_model == "whisper-medium" and saved[-1].stt_model == "whisper-medium"


def test_select_needs_a_model(tmp_path, monkeypatch):
    engine, events, _ = engine_shell(tmp_path)
    assert call(engine, events, {"type": "stt.select"})["ok"] is False


def test_stop_stops_the_sidecar(tmp_path, monkeypatch):
    monkeypatch.setattr(stt_sidecar, "Sidecar", FakeSidecar)
    FakeSidecar.instances.clear()
    engine, events, _ = engine_shell(tmp_path)
    call(engine, events, {"type": "stt.start", "model": "parakeet-unified-en-0.6b"})
    assert call(engine, events, {"type": "stt.stop"})["result"] == {"running": False}
    assert FakeSidecar.instances[0].stopped is True


def test_a_partial_and_a_final_become_stt_events_and_the_live_transcript(tmp_path, monkeypatch):
    monkeypatch.setattr(stt_sidecar, "Sidecar", FakeSidecar)
    FakeSidecar.instances.clear()
    engine, events, _ = engine_shell(tmp_path)
    call(engine, events, {"type": "stt.start", "model": "parakeet-unified-en-0.6b"})
    sidecar = FakeSidecar.instances[0]
    sidecar.on_event({"type": "partial", "text": "Jev", "model": "parakeet-unified-en-0.6b", "t": 1.0})
    sidecar.on_event({"type": "final", "text": "Jev, what time is it?", "model": "parakeet-unified-en-0.6b", "t": 2.0})
    got = []
    while len(got) < 2:
        event = events.get(timeout=5)
        if event.get("type") == "stt":
            got.append(event)
    assert got[0] == {"type": "stt", "event": "partial", "text": "Jev", "model": "parakeet-unified-en-0.6b", "t": 1.0}
    assert got[1]["event"] == "final" and got[1]["text"] == "Jev, what time is it?"
    assert engine.live_transcript["text"] == "Jev, what time is it?" and engine.live_transcript["partial"] is False


def test_an_empty_or_unknown_event_does_not_touch_the_transcript(tmp_path, monkeypatch):
    monkeypatch.setattr(stt_sidecar, "Sidecar", FakeSidecar)
    FakeSidecar.instances.clear()
    engine, events, _ = engine_shell(tmp_path)
    call(engine, events, {"type": "stt.start", "model": "parakeet-unified-en-0.6b"})
    sidecar = FakeSidecar.instances[0]
    sidecar.on_event({"type": "partial", "text": "   ", "model": "x", "t": 1.0})
    sidecar.on_event({"type": "log", "text": "hello"})
    assert engine.live_transcript is None


# -- the catalog and the config ---------------------------------------------------


def test_the_catalog_puts_handy_picks_first_and_knows_their_files():
    rows = stt_catalog.rows()
    assert rows[0]["id"] == "parakeet-unified-en-0.6b" and rows[0]["curated"] is True
    file = stt_catalog.file_for("parakeet-unified-en-0.6b", "")
    assert file["filename"] == "parakeet-unified-en-0.6b-Q8_0.gguf" and file["size"] > 0 and len(file["sha256"]) == 64
    assert stt_catalog.rows(query="parakeet") and all("parakeet" in row["id"].lower() for row in stt_catalog.rows(query="parakeet"))


def test_an_unknown_model_is_refused():
    with pytest.raises(ValueError):
        stt_catalog.model("not-a-model")


def test_the_sidecar_model_and_the_cloud_model_are_separate_fields():
    cfg = Config()
    assert cfg.stt_model == ""  # the sidecar's catalog id, empty until one is chosen
    assert cfg.stt_api_model == "whisper-1"  # the provider's API transcription model


def test_a_cloud_model_name_saved_as_the_sidecar_model_is_reset(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"stt_model": "whisper-1"}), encoding="utf-8")
    assert load_config(path).stt_model == ""  # an older config: not a catalog id, so not a sidecar model
    path.write_text(json.dumps({"stt_model": "parakeet-unified-en-0.6b"}), encoding="utf-8")
    assert load_config(path).stt_model == "parakeet-unified-en-0.6b"


# -- Hugging Face search and the header check ---------------------------------------


def gguf_bytes(architecture="parakeet", streaming=True, name="Test Model"):
    """A minimal GGUF header: magic, v3, one tensor, three metadata keys."""
    def text(value):
        raw = value.encode("utf-8")
        return struct.pack("<Q", len(raw)) + raw

    body = text("general.architecture") + struct.pack("<I", 8) + text(architecture)
    body += text("general.name") + struct.pack("<I", 8) + text(name)
    body += text("stt.capability.streaming") + struct.pack("<I", 7) + struct.pack("<?", streaming)
    return b"GGUF" + struct.pack("<I", 3) + struct.pack("<QQ", 1, 3) + body


def test_a_gguf_header_says_what_the_file_is():
    info = stt_hf.header_info(gguf_bytes("whisper", streaming=False))
    assert info["architecture"] == "whisper" and info["name"] == "Test Model" and info["streaming"] is False
    assert stt_hf.header_info(b"not a gguf file at all, just bytes") == {}


def test_only_a_transcribe_cpp_architecture_is_compatible():
    assert stt_hf.check("parakeet")["compatible"] is True
    assert stt_hf.check("whisper")["compatible"] is True
    assert stt_hf.check("qwen3_asr")["compatible"] is True
    assert stt_hf.check("llama")["compatible"] is False
    assert stt_hf.check("qwen3")["compatible"] is False  # an LLM, not Qwen3-ASR
    assert stt_hf.check("")["compatible"] is False
    assert "silero_vad" not in stt_hf.supported()  # a VAD is not a transcriber


def test_probe_reads_only_the_head_of_the_file(monkeypatch):
    seen = {}

    def fake_get(url, *, start=0, end=None, timeout=30.0):
        seen["url"], seen["end"] = url, end
        return gguf_bytes("parakeet")

    monkeypatch.setattr(stt_hf, "_get", fake_get)
    verdict = stt_hf.probe("handy-computer/x-gguf", "model-Q8_0.gguf")
    assert seen["url"].endswith("/handy-computer/x-gguf/resolve/main/model-Q8_0.gguf")
    assert seen["end"] == stt_hf.HEADER_BYTES - 1  # a range request, never the whole 700 MB
    assert verdict == {"architecture": "parakeet", "compatible": True, "reason": "", "streaming": True}


def test_an_incompatible_probe_is_refused_with_its_reason(monkeypatch):
    monkeypatch.setattr(stt_hf, "_get", lambda url, **kw: gguf_bytes("llama", streaming=False))
    verdict = stt_hf.probe("someone/Llama-GGUF", "llama-Q4_K_M.gguf")
    assert verdict["compatible"] is False and verdict["architecture"] == "llama"
    assert "llama" in verdict["reason"]


def test_an_unreadable_header_is_refused_not_guessed(monkeypatch):
    def boom(url, **kw):
        raise OSError("connection reset")

    monkeypatch.setattr(stt_hf, "_get", boom)
    verdict = stt_hf.probe("someone/x", "x.gguf")
    assert verdict["compatible"] is False and "could not be read" in verdict["reason"]


def test_search_lists_gguf_speech_repositories(monkeypatch):
    monkeypatch.setattr(
        stt_hf,
        "_get_json",
        lambda url, **kw: [
            {"id": "handy-computer/parakeet-unified-en-0.6b-gguf", "downloads": 2158576, "likes": 12, "pipeline_tag": "automatic-speech-recognition", "tags": ["gguf", "automatic-speech-recognition", "other"]},
            {"id": "", "downloads": 1},
        ],
    )
    rows = stt_hf.search("parakeet", 5)
    assert rows == [
        {
            "id": "handy-computer/parakeet-unified-en-0.6b-gguf",
            "downloads": 2158576,
            "likes": 12,
            "gated": False,
            "pipeline": "automatic-speech-recognition",
            "tags": ["gguf", "automatic-speech-recognition"],
            "updated": "",
        }
    ]


def test_files_are_flagged_and_compatible_ones_come_first(monkeypatch):
    tree = [
        {"type": "file", "path": "big-llama-Q4_K_M.gguf", "size": 100, "lfs": {"oid": "a" * 64, "size": 100}},
        {"type": "file", "path": "speech-Q8_0.gguf", "size": 200, "lfs": {"oid": "b" * 64, "size": 200}},
        {"type": "file", "path": "README.md", "size": 10},
    ]
    monkeypatch.setattr(stt_hf, "_get_json", lambda url, **kw: tree)
    monkeypatch.setattr(
        stt_hf,
        "probe",
        lambda repo, path, revision="main", timeout=20.0: (
            {"architecture": "llama", "compatible": False, "reason": "no", "streaming": None}
            if "llama" in path
            else {"architecture": "parakeet", "compatible": True, "reason": "", "streaming": True}
        ),
    )
    rows = stt_hf.files("someone/mixed")
    assert [row["path"] for row in rows] == ["speech-Q8_0.gguf", "big-llama-Q4_K_M.gguf"]
    assert rows[0]["compatible"] is True and rows[0]["quant"] == "Q8_0" and rows[0]["sha256"] == "b" * 64
    assert rows[1]["compatible"] is False and rows[1]["architecture"] == "llama"


def test_engine_hf_search_and_files_call_the_module(tmp_path, monkeypatch):
    engine, events, _ = engine_shell(tmp_path)
    monkeypatch.setattr(stt_hf, "search", lambda query, limit=15: [{"id": f"repo/{query}", "downloads": 1}])
    monkeypatch.setattr(stt_hf, "files", lambda repo, revision="main": [{"path": "x.gguf", "compatible": True}])
    assert call(engine, events, {"type": "stt.hf_search", "query": "parakeet"})["result"] == [{"id": "repo/parakeet", "downloads": 1}]
    assert call(engine, events, {"type": "stt.hf_files", "repo": "a/b"})["result"] == [{"path": "x.gguf", "compatible": True}]
    assert call(engine, events, {"type": "stt.hf_files"})["ok"] is False


def test_an_incompatible_download_is_refused_before_any_bytes_move(tmp_path, monkeypatch):
    from jevdive import decision_tab

    called = []
    monkeypatch.setattr(decision_tab, "download_gguf", lambda *a, **k: called.append(a))
    monkeypatch.setattr(stt_hf, "probe", lambda repo, path, revision="main": {"architecture": "llama", "compatible": False, "reason": "transcribe.cpp does not load 'llama' models", "streaming": None})
    engine, events, _ = engine_shell(tmp_path)
    reply = call(engine, events, {"type": "stt.hf_download", "repo": "x/y", "filename": "llama-Q4_K_M.gguf"})
    assert reply["ok"] is False and "Refused" in reply["error"] and "llama" in reply["error"]
    assert called == [] and engine.cfg.stt_model == ""


def test_a_compatible_download_lands_in_the_speech_folder_and_becomes_the_chosen_model(tmp_path, monkeypatch):
    from jevdive import decision_tab

    def fake_download(repo, filename, directory, *, revision="main", sha256="", on_progress=None, cancel=None):
        (Path(directory) / Path(filename).name).write_bytes(b"gguf")
        if on_progress:
            on_progress(4, 4)
        return Path(directory) / Path(filename).name

    monkeypatch.setattr(decision_tab, "download_gguf", fake_download)
    monkeypatch.setattr(stt_hf, "probe", lambda repo, path, revision="main": {"architecture": "parakeet", "compatible": True, "reason": "", "streaming": True})
    engine, events, saved = engine_shell(tmp_path)
    # a catalog file found on Hugging Face keeps its catalog id
    reply = call(engine, events, {"type": "stt.hf_download", "repo": "handy-computer/parakeet-ultra-gguf", "filename": "parakeet-ultra-Q8_0.gguf", "sha256": "c" * 64, "size": 4})
    assert reply["ok"] is True and reply["result"]["model_id"] == "parakeet-ultra"
    for _ in range(200):
        if engine.cfg.stt_model:
            break
        time.sleep(0.01)
    assert engine.cfg.stt_model == "parakeet-ultra" and saved[-1].stt_model == "parakeet-ultra"
    assert (tmp_path / "parakeet-ultra-Q8_0.gguf").is_file()
    models = call(engine, events, {"type": "stt.status"})["result"]["models"]
    assert models[0]["id"] == "parakeet-ultra" and models[0]["custom"] is False

    # a file the catalog does not know is listed as a custom model under its file stem
    engine.cfg.stt_model = ""
    call(engine, events, {"type": "stt.hf_download", "repo": "someone/own-gguf", "filename": "my-finetune-Q5_K_M.gguf"})
    for _ in range(200):
        if engine.cfg.stt_model:
            break
        time.sleep(0.01)
    assert engine.cfg.stt_model == "my-finetune-Q5_K_M"
    models = call(engine, events, {"type": "stt.status"})["result"]["models"]
    custom = [model for model in models if model["custom"]]
    assert [model["id"] for model in custom] == ["my-finetune-Q5_K_M"]


def test_installed_catalog_models_are_not_listed_twice(tmp_path, monkeypatch):
    (tmp_path / "parakeet-unified-en-0.6b-Q8_0.gguf").write_bytes(b"x")
    (tmp_path / "something.part").write_bytes(b"x")
    engine, events, _ = engine_shell(tmp_path)
    models = call(engine, events, {"type": "stt.status"})["result"]["models"]
    assert [model["id"] for model in models] == ["parakeet-unified-en-0.6b"]
    assert models[0]["custom"] is False


def test_a_catalog_model_with_a_non_default_quant_is_listed_under_its_catalog_id(tmp_path):
    (tmp_path / "canary-180m-flash-Q4_K_M.gguf").write_bytes(b"x")  # not the catalog's default quant
    engine, events, _ = engine_shell(tmp_path)
    models = call(engine, events, {"type": "stt.status"})["result"]["models"]
    assert models == [
        {
            "id": "canary-180m-flash",
            "name": models[0]["name"],
            "file": "canary-180m-flash-Q4_K_M.gguf",
            "size": models[0]["size"],
            "streaming": models[0]["streaming"],
            "custom": False,
        }
    ]
