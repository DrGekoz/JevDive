"""The Magnitude engine API layer: status, catalog, adding models, downloading, drafters."""

import json
import urllib.error

import pytest

from jevdive import magnitude
from jevdive.config import Config


def fake_api(routes):
    """A stand-in for magnitude.api: routes[(method, path)] -> payload (or a callable)."""
    calls = []

    def api(method, path, body=None, *, port=10101, timeout=60.0):
        calls.append((method, path, body, port))
        handler = routes.get((method, path))
        if handler is None:
            raise magnitude.MagnitudeError(f"unexpected {method} {path}")
        return handler(body) if callable(handler) else handler

    api.calls = calls
    return api


CONFIG = {"roots": [], "added": [], "hidden": [], "drafters": [], "contexts": []}
EXPLORE = {
    "models": [
        {
            "id": "hf:unsloth/Qwen3.5-4B-MTP-GGUF/Qwen3.5-4B-UD-Q4_K_XL.gguf",
            "displayName": "Qwen3.5 4B",
            "variantLabel": "Q4",
            "quant": {
                "repository": "unsloth/Qwen3.5-4B-MTP-GGUF",
                "path": "Qwen3.5-4B-UD-Q4_K_XL.gguf",
                "revision": "86835bf9949e4d14d6860f7910b1340ad4f271a9",
                "downloadBytes": 3666233216,
            },
            "drafter": {"method": {"_tag": "DFlash"}},
        }
    ]
}


def test_preset_points_at_jevdive_s_own_engine_port():
    from jevdive.config import PRESETS

    base, _, env = PRESETS["magnitude"]
    assert base == "http://127.0.0.1:10101/v1" and env is None
    assert base == magnitude.BASE_URL and magnitude.ENGINE_PORT == 10101  # 10100 belongs to Magnitude's own app


def test_resolve_asks_the_engine_which_model_is_loaded(monkeypatch):
    monkeypatch.setattr(magnitude, "default_model", lambda port=10101: "hf:org/m.gguf")
    base, model, key = Config(provider="magnitude").resolve()
    assert base == "http://127.0.0.1:10101/v1"
    assert model == "hf:org/m.gguf" and key == "not-needed"


def test_resolve_keeps_an_explicit_model(monkeypatch):
    monkeypatch.setattr(magnitude, "default_model", lambda port=10101: "hf:org/m.gguf")
    assert Config(provider="magnitude", model="my-model").resolve()[1] == "my-model"


def test_status_reads_health_models_and_the_loaded_instance(monkeypatch):
    monkeypatch.setattr(magnitude, "health", lambda port=10101, timeout=2.0: {"instanceId": "jevdive", "version": "0.1.0", "origin": "http://127.0.0.1:10101"})
    monkeypatch.setattr(magnitude, "service_models", lambda port=10101: [{"id": "hf:org/m.gguf", "name": "gemma"}])
    monkeypatch.setattr(magnitude, "instances", lambda port=10101: [
        {"id": "instance-jevdive-1", "modelId": "hf:org/m.gguf", "lifecycle": {"_tag": "Stopped"}},
        {"id": "instance-jevdive-2", "modelId": "hf:org/m.gguf", "lifecycle": {"_tag": "Ready"}},
    ])
    state = magnitude.status()
    assert state.running and state.version == "0.1.0" and state.models == 1
    assert state.engine == "bundled" and state.active_model == "hf:org/m.gguf"  # the loaded model, not the first servable
    assert "engine bundled" in magnitude.describe(state)


def test_status_has_no_active_model_when_nothing_is_loaded(monkeypatch):
    monkeypatch.setattr(magnitude, "health", lambda port=10101, timeout=2.0: {"instanceId": "jevdive", "version": "0.1.0"})
    monkeypatch.setattr(magnitude, "service_models", lambda port=10101: [{"id": "hf:org/m.gguf", "name": "gemma"}])
    monkeypatch.setattr(magnitude, "instances", lambda port=10101: [])
    assert magnitude.status().active_model == ""


def test_status_is_off_when_nothing_answers(monkeypatch):
    monkeypatch.setattr(magnitude, "health", lambda port=10101, timeout=2.0: None)
    state = magnitude.status()
    assert state.running is False
    assert "no Magnitude engine" in magnitude.describe(state)


def test_status_names_magnitude_s_own_service(monkeypatch):
    monkeypatch.setattr(magnitude, "health", lambda port=10101, timeout=2.0: {"service": "magnitude-acn", "version": "0.3.48"})
    monkeypatch.setattr(magnitude, "service_models", lambda port=10101: [])

    def no_instances(port=10101):
        raise magnitude.MagnitudeError("GET /api/v1/instances did not return JSON")

    monkeypatch.setattr(magnitude, "instances", no_instances)
    assert magnitude.status().engine == "magnitude-service"
    # its own app keeps the loaded model in its model list
    monkeypatch.setattr(magnitude, "service_models", lambda port=10101: [{"id": "hf:org/m.gguf", "name": "gamma"}])
    assert magnitude.status().active_model == "gamma"


def test_default_model_prefers_the_loaded_instance(monkeypatch):
    monkeypatch.setattr(magnitude, "instances", lambda port=10101: [
        {"id": "instance-jevdive-3", "modelId": "hf:org/loaded.gguf", "lifecycle": {"_tag": "Ready"}},
    ])
    monkeypatch.setattr(magnitude, "service_models", lambda port=10101: [{"id": "hf:org/other.gguf"}])
    assert magnitude.default_model() == "hf:org/loaded.gguf"
    monkeypatch.setattr(magnitude, "instances", lambda port=10101: [])
    assert magnitude.default_model() == "hf:org/other.gguf"


def test_explore_local_models_and_downloads_parse_their_payloads(monkeypatch):
    monkeypatch.setattr(
        magnitude,
        "api",
        fake_api(
            {
                ("GET", "/api/v1/explore"): EXPLORE,
                ("GET", "/api/v1/local-models"): {"models": [{"modelId": "hf:org/m.gguf", "state": {"_tag": "NotInstalled"}}]},
                ("GET", "/api/v1/downloads"): {"downloads": [{"id": "d1", "forModel": "hf:org/m.gguf"}]},
            }
        ),
    )
    assert magnitude.explore()[0]["id"].endswith("Q4_K_XL.gguf")
    assert magnitude.local_models()[0]["modelId"] == "hf:org/m.gguf"
    assert magnitude.downloads()[0]["id"] == "d1"


def test_add_model_merges_the_configuration_and_puts_it_back(monkeypatch):
    api = fake_api({("GET", "/api/v1/local-models/configuration"): dict(CONFIG), ("PUT", "/api/v1/local-models/configuration"): {"ok": True}})
    monkeypatch.setattr(magnitude, "api", api)
    added = magnitude.add_model("unsloth/Qwen3.5-4B-MTP-GGUF", "Qwen3.5-4B-UD-Q4_K_XL.gguf", "86835bf", drafter="auto")
    assert added["modelId"] == "hf:unsloth/Qwen3.5-4B-MTP-GGUF/Qwen3.5-4B-UD-Q4_K_XL.gguf"
    method, path, body, _port = api.calls[1]
    assert method == "PUT" and path == "/api/v1/local-models/configuration"
    assert body["added"] == [{"repository": "unsloth/Qwen3.5-4B-MTP-GGUF", "path": "Qwen3.5-4B-UD-Q4_K_XL.gguf", "revision": "86835bf"}]
    assert body["drafters"] == [{"modelId": added["modelId"], "drafter": {"_tag": "Auto"}}]


def test_add_model_replaces_an_existing_entry_instead_of_duplicating(monkeypatch):
    existing = dict(CONFIG)
    existing["added"] = [{"repository": "r", "path": "p.gguf", "revision": "old"}]
    existing["drafters"] = [{"modelId": "hf:r/p.gguf", "drafter": {"_tag": "None"}}]
    api = fake_api({("GET", "/api/v1/local-models/configuration"): existing, ("PUT", "/api/v1/local-models/configuration"): {"ok": True}})
    monkeypatch.setattr(magnitude, "api", api)
    magnitude.add_model("r", "p.gguf", "new", drafter="auto")
    body = api.calls[1][2]
    assert body["added"] == [{"repository": "r", "path": "p.gguf", "revision": "new"}]
    assert body["drafters"] == [{"modelId": "hf:r/p.gguf", "drafter": {"_tag": "Auto"}}]


def test_set_drafter_pairs_or_turns_off(monkeypatch):
    api = fake_api({("GET", "/api/v1/local-models/configuration"): dict(CONFIG), ("PUT", "/api/v1/local-models/configuration"): {"ok": True}})
    monkeypatch.setattr(magnitude, "api", api)
    magnitude.set_drafter("hf:r/p.gguf", "none")
    assert api.calls[1][2]["drafters"] == [{"modelId": "hf:r/p.gguf", "drafter": {"_tag": "None"}}]
    with pytest.raises(magnitude.MagnitudeError):
        magnitude.set_drafter("hf:r/p.gguf", "magic")


def test_start_download_posts_the_model_id(monkeypatch):
    api = fake_api({("POST", "/api/v1/downloads"): {"download": {"id": "d1", "forModel": "hf:r/p.gguf"}}})
    monkeypatch.setattr(magnitude, "api", api)
    assert magnitude.start_download("hf:r/p.gguf")["id"] == "d1"
    assert api.calls[0][2] == {"modelId": "hf:r/p.gguf"}


def test_pull_adds_the_catalog_model_then_waits_for_its_download(monkeypatch):
    model_id = EXPLORE["models"][0]["id"]
    states = [
        [{"forModel": model_id, "state": {"_tag": "Downloading", "completedBytes": 1, "totalBytes": 2}}],
        [],
    ]
    api = fake_api(
        {
            ("GET", "/api/v1/explore"): EXPLORE,
            ("GET", "/api/v1/local-models/configuration"): dict(CONFIG),
            ("PUT", "/api/v1/local-models/configuration"): {"ok": True},
            ("POST", "/api/v1/downloads"): {"download": {"id": "d1", "forModel": model_id}},
            ("GET", "/api/v1/downloads"): lambda body: {"downloads": states.pop(0)},
        }
    )
    monkeypatch.setattr(magnitude, "api", api)
    monkeypatch.setattr(magnitude.time, "sleep", lambda seconds: None)
    seen = []
    result = magnitude.pull(model_id, progress=lambda d: seen.append(d["state"]["_tag"]))
    assert result["modelId"] == model_id and seen == ["Downloading"]
    assert any(call[0] == "PUT" for call in api.calls) and any(call[1] == "/api/v1/downloads" for call in api.calls)


def test_pull_refuses_a_model_that_is_not_in_the_catalog(monkeypatch):
    monkeypatch.setattr(magnitude, "api", fake_api({("GET", "/api/v1/explore"): EXPLORE}))
    with pytest.raises(magnitude.MagnitudeError) as caught:
        magnitude.pull("hf:nope/none.gguf")
    assert "not in the engine's catalog" in str(caught.value)


def test_download_summary_shows_progress_and_speed():
    line = magnitude.download_summary(
        {"state": {"_tag": "Downloading", "completedBytes": 2_000_000_000, "totalBytes": 4_000_000_000, "bytesPerSecond": 12_500_000}}
    )
    assert "Downloading 50%" in line and "12.5 MB/s" in line
    assert magnitude.download_summary({"state": {"_tag": "Queued"}}) == "Queued"


def test_api_turns_http_errors_into_magnitude_errors(monkeypatch):
    def boom(*args, **kwargs):
        raise urllib.error.HTTPError("http://x", 404, "nope", {}, None)

    monkeypatch.setattr(magnitude.urllib.request, "urlopen", boom)
    with pytest.raises(magnitude.MagnitudeError):
        magnitude.api("GET", "/nope")
