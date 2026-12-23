"""The Magnitude panel's data: assessments, recommendations, installed models, load, stop."""

from __future__ import annotations

import time

import pytest

from jevdive import magnitude, magnitude_tab

A = "hf:org/LFM3-1.7B-GGUF/LFM3-1.7B-QAD-Q4_0.gguf"
B = "hf:unsloth/Qwen3.5-4B-MTP-GGUF/Qwen3.5-4B-UD-Q4_K_XL.gguf"
C = "hf:org/Qwen4-35B-A3B-GGUF/Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf"
D = "hf:org/Giant-70B-GGUF/Giant-70B-UD-Q4_K_XL.gguf"


def entry(model_id: str, *, fits: bool = True, tok: float = 40.4, device: float = 4.3e9, host: float = 0.0, disk: float = 0.0,
          context: int = 131072, residency: str = "Resident", reasoning: bool = True) -> dict:
    profile: dict = {"_tag": "Fits" if fits else "DoesNotFit"}
    if fits:
        profile.update(
            {
                "served": {"contextLength": context},
                "placement": {"deviceBytes": device, "hostBytes": host, "diskBytes": disk},
                "memoryBreakdown": {"weightsBytes": 3.75e9},
                "residency": {
                    "_tag": residency,
                    "performance": {
                        "_tag": "Estimated",
                        "samples": [
                            {"contextTokens": 25000, "estimatedTokensPerSecond": tok},
                            {"contextTokens": 50000, "estimatedTokensPerSecond": tok * 1.1},
                        ],
                    },
                },
            }
        )
    return {
        "subject": {"modelId": model_id},
        "state": {
            "_tag": "Assessed",
            "capabilities": {"vision": False, "tools": True, "reasoning": {"supported": reasoning}},
            "profiles": [profile],
        },
    }


SNAPSHOT = {"models": {"entries": [
    entry(A, tok=77.4, device=1.04e9, context=262144),
    entry(B, tok=40.4, device=4.25e9, context=131072),
    entry(C, tok=8.9, device=3.5e9, host=12.7e9, disk=7.0e9, context=262144, residency="Streamed"),
    entry(D, fits=False),
]}}

EXPLORE = {"models": [
    {"id": A, "displayName": "Liquid LFM3 1.7B", "variantLabel": "Q4 QAT", "quant": {"name": "QAD-Q4_0", "downloadBytes": 1049615680, "repository": "LiquidAI/LFM3-1.7B-GGUF"}},
    {"id": B, "displayName": "Qwen3.5 4B", "variantLabel": "Q4", "quant": {"name": "UD-Q4_K_XL", "downloadBytes": 3666233216, "repository": "unsloth/Qwen3.5-4B-MTP-GGUF"}},
    {"id": C, "displayName": "Qwen4 35B-A3B", "variantLabel": "Q4", "quant": {"name": "UD-Q4_K_XL", "downloadBytes": 6590000000, "repository": "org/Qwen4-35B-A3B-GGUF"}},
    {"id": D, "displayName": "Giant 70B", "variantLabel": "Q4", "quant": {"name": "UD-Q4_K_XL", "downloadBytes": 42000000000, "repository": "org/Giant-70B-GGUF"}},
]}

LOCAL = {"models": [
    {"modelId": A, "displayName": "Liquid LFM3 1.7B", "variantLabel": "Q4 QAT", "sizeBytes": 1049615680, "state": {"_tag": "Ready"}},
    {"modelId": B, "displayName": "Qwen3.5 4B", "variantLabel": "Q4", "sizeBytes": 3666233216, "state": {"_tag": "Ready"}},
]}

INSTANCES = {"instances": [
    {"id": "instance-jevdive-1", "modelId": A, "lifecycle": {"_tag": "Stopped", "reason": "user_stop"}},
    {"id": "instance-jevdive-2", "modelId": B, "lifecycle": {"_tag": "Ready"}},
]}


def wire(monkeypatch, routes):
    calls = []

    def api(method, path, body=None, *, port=10101, timeout=60.0):
        calls.append((method, path, body))
        handler = routes.get((method, path))
        if handler is None:
            raise magnitude.MagnitudeError(f"unexpected {method} {path}")
        return handler(body) if callable(handler) else handler

    monkeypatch.setattr(magnitude, "api", api)
    return calls


def panel_routes(extra: dict | None = None):
    routes = {
        ("GET", "/api/v1/model-assessments"): SNAPSHOT,
        ("GET", "/api/v1/explore"): EXPLORE,
        ("GET", "/api/v1/local-models"): LOCAL,
        ("GET", "/api/v1/instances"): INSTANCES,
    }
    routes.update(extra or {})
    return routes


# -- assessments and recommendations --------------------------------------------


def test_the_assessment_keeps_the_fitting_profile_s_speed_placement_and_context():
    found = magnitude_tab.assessments_by_id(SNAPSHOT)
    assert set(found) == {A, B, C, D}
    qwen = found[B]
    assert qwen["fits"] is True and qwen["tok_s"] == 40.4 and qwen["peak_tok_s"] == 44.4
    assert qwen["context_tokens"] == 131072 and qwen["residency"] == "Resident"
    assert qwen["device_bytes"] == int(4.25e9) and qwen["host_bytes"] == 0 and qwen["disk_bytes"] == 0
    assert qwen["reasoning"] is True and qwen["tools"] is True
    streamed = found[C]
    assert streamed["fits"] is True and streamed["residency"] == "Streamed"
    assert streamed["host_bytes"] > 0 and streamed["disk_bytes"] > 0
    giant = found[D]
    assert giant["fits"] is False and giant["tok_s"] is None and giant["device_bytes"] == 0


def test_recommendations_are_the_models_that_fit_sorted_by_estimated_speed(monkeypatch):
    wire(monkeypatch, panel_routes())
    result = magnitude_tab.recommendations()
    ids = [row["id"] for row in result["recommended"]]
    assert ids == [A, B, C]  # D does not fit, so it is not recommended
    assert result["does_not_fit"] == 1
    first = result["recommended"][0]
    assert first["tok_s"] == 77.4 and first["name"] == "Liquid LFM3 1.7B"
    assert first["download_bytes"] == 1049615680 and first["context_tokens"] == 262144
    assert first["installed"] is True and result["recommended"][2]["installed"] is False


def test_a_catalog_model_with_no_assessment_is_left_out_of_the_recommendations(monkeypatch):
    routes = panel_routes()
    routes[("GET", "/api/v1/model-assessments")] = {"models": {"entries": [entry(A, tok=77.4, device=1.04e9)]}}
    wire(monkeypatch, routes)
    result = magnitude_tab.recommendations()
    assert [row["id"] for row in result["recommended"]] == [A]
    assert result["does_not_fit"] == 0


# -- installed models, load, stop -----------------------------------------------


def test_installed_rows_attach_speed_placement_and_whether_the_model_is_loaded(monkeypatch):
    wire(monkeypatch, panel_routes())
    rows = {row["id"]: row for row in magnitude_tab.installed_rows()}
    assert rows[B]["loaded"] is True and rows[B]["instance"] == "instance-jevdive-2"
    assert rows[A]["loaded"] is False  # its only instance is Stopped
    assert rows[B]["tok_s"] == 40.4 and rows[B]["device_bytes"] == int(4.25e9)
    assert rows[B]["size_bytes"] == 3666233216 and rows[B]["state"] == "Ready"


def test_stop_instance_unloads_every_loaded_model_and_skips_stopped_ones(monkeypatch):
    stopped = []

    def stop(body):
        stopped.append(True)
        return {}

    calls = wire(monkeypatch, panel_routes({("POST", "/api/v1/instances/instance-jevdive-2/stop"): stop}))
    result = magnitude_tab.stop_instance()
    assert result == {"ok": True, "stopped": ["instance-jevdive-2"]}
    assert stopped == [True]
    assert ("POST", "/api/v1/instances/instance-jevdive-1/stop", {}) not in calls


def test_stop_instance_reports_a_refused_stop(monkeypatch):
    def refuse(body):
        raise magnitude.MagnitudeError("HTTP 500: nope")

    wire(monkeypatch, panel_routes({("POST", "/api/v1/instances/instance-jevdive-2/stop"): refuse}))
    result = magnitude_tab.stop_instance()
    assert result["ok"] is False and result["stopped"] == [] and "nope" in result["error"]


def test_load_model_posts_the_model_id_and_returns_the_instance(monkeypatch):
    loaded = {}

    def start(body):
        loaded.update(body)
        return {"id": "instance-jevdive-3", "modelId": body["modelId"], "lifecycle": {"_tag": "Ready"}}

    calls = wire(monkeypatch, {("POST", "/api/v1/instances"): start})
    result = magnitude.load_model(B)
    assert loaded == {"modelId": B} and result["lifecycle"]["_tag"] == "Ready"
    assert calls[-1] == ("POST", "/api/v1/instances", {"modelId": B})


# -- the panel's status ----------------------------------------------------------


def test_status_names_the_loaded_model_and_counts_installed_models(monkeypatch):
    monkeypatch.setattr(magnitude_tab, "free_vram_gb", lambda: 5.8)
    wire(monkeypatch, panel_routes())
    monkeypatch.setattr(magnitude, "status", lambda port=10101: magnitude.MagnitudeStatus(
        running=True, version="0.1.0", active_model=B, address="127.0.0.1:10101", models=2, engine="bundled"))
    monkeypatch.setattr(magnitude, "engine_exe", lambda: "magnitude-inference.exe")
    monkeypatch.setattr("jevdive.decision_tab.gpu_vram_gb", lambda: 8.0)
    state = magnitude_tab.status(decision_vram_gb=2.5)
    assert state["running"] is True and state["engine"] == "bundled"
    assert state["active_model"] == "Qwen3.5 4B" and state["loaded_id"] == B
    assert state["models"] == 2 and state["vram_gb"] == 8.0 and state["decision_vram_gb"] == 2.5
    assert state["free_vram_gb"] == 5.8 and state["installed"] is True


def test_status_reports_no_active_model_when_nothing_is_loaded(monkeypatch):
    monkeypatch.setattr(magnitude_tab, "free_vram_gb", lambda: 6.0)
    wire(monkeypatch, panel_routes({("GET", "/api/v1/instances"): {"instances": []}}))
    monkeypatch.setattr(magnitude, "status", lambda port=10101: magnitude.MagnitudeStatus(
        running=True, version="0.1.0", active_model="", address="127.0.0.1:10101", models=2, engine="bundled"))
    monkeypatch.setattr("jevdive.decision_tab.gpu_vram_gb", lambda: 8.0)
    state = magnitude_tab.status()
    assert state["active_model"] == "" and state["loaded_id"] == ""


# -- the engine commands ---------------------------------------------------------


def engine_with(provider: str = "magnitude"):
    from jevdive.config import Config
    from jevdive.engine import Engine

    events: list[dict] = []
    saved: list[Config] = []
    eng = Engine(Config(provider=provider), events.append, lambda e: None, save=saved.append)
    return eng, events, saved


def wait_for(events: list[dict], state: str, timeout: float = 5.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        for event in list(events):
            if event.get("type") == "magnitude" and event.get("state") == state:
                return event
        time.sleep(0.02)
    raise AssertionError(f"no magnitude {state!r} event in {events}")


def test_the_load_command_makes_the_model_the_provider_s_model(monkeypatch):
    eng, events, saved = engine_with()
    loaded: list[str] = []
    monkeypatch.setattr(magnitude, "load_model", lambda model_id, **kw: loaded.append(model_id) or {
        "id": "instance-jevdive-3", "modelId": model_id, "lifecycle": {"_tag": "Ready"}})
    assert eng.magnitude_load({"model_id": B}) == {"started": True, "model": B}
    event = wait_for(events, "loaded")
    assert event["model"] == B
    assert loaded == [B] and eng.cfg.model == B and [c.model for c in saved] == [B]
    with pytest.raises(ValueError, match="model_id is required"):
        eng.magnitude_load({})


def test_a_load_failure_is_reported_and_leaves_the_model_alone(monkeypatch):
    eng, events, saved = engine_with()

    def refuse(model_id, **kw):
        raise magnitude.MagnitudeError("model cannot currently be admitted (409)")

    monkeypatch.setattr(magnitude, "load_model", refuse)
    eng.magnitude_load({"model_id": B})
    event = wait_for(events, "error")
    assert "409" in event["text"] and eng.cfg.model is None and saved == []


def test_picking_a_model_downloads_it_with_its_drafter_then_loads_it(monkeypatch):
    from test_magnitude import CONFIG, EXPLORE as CATALOG

    eng, events, saved = engine_with()
    calls = []

    def api(method, path, body=None, *, port=10101, timeout=60.0):
        calls.append((method, path, body))
        if (method, path) == ("GET", "/api/v1/explore"):
            return CATALOG
        if (method, path) == ("GET", "/api/v1/local-models/configuration"):
            return dict(CONFIG)
        if (method, path) == ("PUT", "/api/v1/local-models/configuration"):
            return {"ok": True}
        if (method, path) == ("POST", "/api/v1/downloads"):
            return {"download": {"forModel": body["modelId"], "state": {"_tag": "Downloading"}}}
        if (method, path) == ("GET", "/api/v1/downloads"):
            return {"downloads": []}  # finished
        raise AssertionError(f"unexpected {method} {path}")

    monkeypatch.setattr(magnitude, "api", api)
    monkeypatch.setattr(magnitude.time, "sleep", lambda s: None)
    loaded: list[str] = []
    monkeypatch.setattr(magnitude, "load_model", lambda model_id, **kw: loaded.append(model_id) or {"id": "i", "modelId": model_id})
    model_id = CATALOG["models"][0]["id"]
    eng.magnitude_pull({"model_id": model_id})
    event = wait_for(events, "done")
    put = next(call for call in calls if call[0] == "PUT")
    drafter = [d for d in put[2]["drafters"] if d["modelId"] == model_id]
    assert drafter and drafter[0]["drafter"] == {"_tag": "Auto"}  # downloaded with its recommended drafter
    assert loaded == [model_id] and eng.cfg.model == model_id
    assert event["model"] == model_id and [c.model for c in saved] == [model_id]


def test_switching_the_llm_away_from_magnitude_unloads_its_model(monkeypatch):
    stopped: list[str] = []
    monkeypatch.setattr(magnitude_tab, "stop_instance", lambda: stopped.append("stop") or {"ok": True, "stopped": ["instance-jevdive-2"]})
    eng, events, _ = engine_with(provider="magnitude")
    eng.save_settings({"provider": "openai"})
    wait_for(events, "stopped")
    assert stopped == ["stop"]
    assert eng.cfg.provider == "openai"


def test_only_a_switch_away_from_magnitude_unloads(monkeypatch):
    stopped: list[str] = []
    monkeypatch.setattr(magnitude_tab, "stop_instance", lambda: stopped.append("stop") or {"ok": True, "stopped": []})
    cloud, _, _ = engine_with(provider="openai")
    cloud.save_settings({"provider": "magnitude"})  # to Magnitude: nothing to unload
    time.sleep(0.15)
    assert stopped == []
    cloud.save_settings({"provider": "openai"})  # away from Magnitude: the one unload
    time.sleep(0.2)
    assert stopped == ["stop"]
    cloud.save_settings({"provider": "openai"})  # cloud to cloud: nothing
    local, _, _ = engine_with(provider="magnitude")
    local.save_settings({"provider": "magnitude"})  # same provider: nothing
    time.sleep(0.2)
    assert stopped == ["stop"]
