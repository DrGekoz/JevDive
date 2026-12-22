"""The Magnitude provider: its service, its CLI and the drafter pairing."""

import json
import subprocess

import pytest

from jevdive import magnitude
from jevdive.config import Config

STATUS_TEXT = """Magnitude service
  Runtime         Ready
  Owner           Desktop
  Version         0.3.48
  Address         127.0.0.1:10100
  Active model    google gemma 4 7 9b (Q5_K_M)
"""

MODELS = {
    "object": "list",
    "data": [
        {"id": "hf:org/gemma-4-7-9b/gemma-4-E4B-it-Q5_K_M.gguf", "name": "google gemma 4 7 9b", "context_length": 131072},
        {"id": "hf:org/other/model.gguf", "name": "other model", "context_length": 8192},
    ],
}

RECOMMEND = {
    "initializing": False,
    "models": [
        {
            "base": "qwen4-35b-a3b",
            "meetsTarget": True,
            "model": {
                "modelId": "hf:ISTA/Qwen4-35B-A3B/IQ3.gguf",
                "servingState": {
                    "speculativeMethod": {"_tag": "DFlash2"},
                    "assessment": {"residency": {"performance": {"samples": [{"estimatedTokensPerSecond": 24.4}]}}},
                },
            },
        }
    ],
}


def fake_cli(calls, stdout="", payload=None):
    def run(args, timeout=120.0):
        calls.append(args)
        text = json.dumps(payload) if payload is not None else stdout
        return subprocess.CompletedProcess(["magnitude", *args], 0, text, "")

    return run


def test_preset_points_at_the_local_service():
    base, _, env = __import__("jevdive.config", fromlist=["PRESETS"]).PRESETS["magnitude"]
    assert base == "http://127.0.0.1:10100/inference/v1" and env is None


def test_resolve_asks_the_service_which_model_is_loaded(monkeypatch):
    monkeypatch.setattr(magnitude, "_run", fake_cli([], STATUS_TEXT))
    monkeypatch.setattr(magnitude, "_get", lambda path, timeout=4.0: MODELS)
    base, model, key = Config(provider="magnitude").resolve()
    assert base == "http://127.0.0.1:10100/inference/v1"
    assert model == "hf:org/gemma-4-7-9b/gemma-4-E4B-it-Q5_K_M.gguf"
    assert key == "not-needed"


def test_resolve_keeps_an_explicit_model(monkeypatch):
    monkeypatch.setattr(magnitude, "_run", fake_cli([], STATUS_TEXT))
    monkeypatch.setattr(magnitude, "_get", lambda path, timeout=4.0: MODELS)
    assert Config(provider="magnitude", model="my-model").resolve()[1] == "my-model"


def test_status_reads_the_cli_and_counts_the_models(monkeypatch):
    calls = []
    monkeypatch.setattr(magnitude, "_run", fake_cli(calls, STATUS_TEXT))
    monkeypatch.setattr(magnitude, "_get", lambda path, timeout=4.0: MODELS)
    state = magnitude.status()
    assert state.running is True and state.version == "0.3.48"
    assert state.active_model == "google gemma 4 7 9b (Q5_K_M)" and state.models == 2
    assert "0.3.48" in magnitude.describe(state) and "127.0.0.1:10100" in magnitude.describe(state)


def test_status_says_so_when_the_service_is_down(monkeypatch):
    def failing_get(path, timeout=4.0):
        raise OSError("connection refused")

    monkeypatch.setattr(magnitude, "_run", fake_cli([], ""))
    monkeypatch.setattr(magnitude, "_get", failing_get)
    state = magnitude.status()
    assert state.running is False and state.models == 0
    assert "not running" in magnitude.describe(state)


def test_models_lists_what_the_service_serves(monkeypatch):
    monkeypatch.setattr(magnitude, "_get", lambda path, timeout=4.0: MODELS)
    assert [m["id"] for m in magnitude.models()][0].endswith("Q5_K_M.gguf")
    assert magnitude.available() is True


def test_default_model_falls_back_to_the_first_listed(monkeypatch):
    monkeypatch.setattr(magnitude, "_run", fake_cli([], ""))  # status unavailable
    monkeypatch.setattr(magnitude, "_get", lambda path, timeout=4.0: {"data": MODELS["data"][1:]})
    assert magnitude.default_model() == "hf:org/other/model.gguf"


def test_set_drafter_pairs_a_model_with_its_drafter(monkeypatch):
    calls = []
    monkeypatch.setattr(magnitude, "_run", fake_cli(calls, payload={"drafter": "DFlash2"}))
    assert magnitude.set_drafter("hf:org/m.gguf", "auto") == {"drafter": "DFlash2"}
    assert calls == [["models", "drafter", "hf:org/m.gguf", "auto", "--json"]]


def test_recommend_parses_the_ranking(monkeypatch):
    calls = []
    monkeypatch.setattr(magnitude, "_run", fake_cli(calls, payload=RECOMMEND))
    rows = magnitude.recommend()
    assert rows[0]["model"]["servingState"]["speculativeMethod"]["_tag"] == "DFlash2"
    assert calls == [["models", "recommend", "--json"]]


def test_load_and_stop_use_the_model_id(monkeypatch):
    calls = []
    monkeypatch.setattr(magnitude, "_run", fake_cli(calls, payload={"ok": True}))
    magnitude.load("hf:org/m.gguf")
    magnitude.stop()
    assert calls[0] == ["models", "load", "hf:org/m.gguf", "--json"]
    assert calls[1] == ["models", "stop", "--json"]


def test_a_missing_cli_is_a_clear_error(monkeypatch):
    monkeypatch.setattr(magnitude, "executable", lambda: None)
    with pytest.raises(magnitude.MagnitudeError) as caught:
        magnitude.recommend()
    assert "not installed" in str(caught.value)
