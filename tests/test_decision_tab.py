"""The Decision Model tab: chain order, Test, status rows, downloads and keys."""

import hashlib
import io
import json
import time

import pytest

from jevdive import decision_tab, secrets
from jevdive.config import Config, save_config
from jevdive.decision.fallback import chain_names
from jevdive.decision.models import DecisionRequest
from jevdive.decision.providers import build_decision_model, provider_names
from jevdive.decision.request import validate_request
from test_engine import Shell


def _request():
    return DecisionRequest.from_validated(validate_request(decision_tab.TEST_REQUEST))


# -- the chain -----------------------------------------------------------------


def test_reordering_the_chain_changes_which_provider_answers_first():
    switches = []
    cfg = Config(decision_provider="mock", decision_fallback="kev", decision_base_url="http://127.0.0.1:9")
    assert decision_tab.set_chain(cfg, ["mock", "kev"]) == ["mock", "kev"]
    assert provider_names(cfg) == ["mock", "kev"]

    chain = build_decision_model(cfg, on_switch=switches.append)
    assert chain_names(chain) == ["mock", "kev"]  # the kev provider names itself Kev, not OpenJev
    chain.score(_request())
    assert chain.active_name == "mock" and switches == []

    # the same two providers the other way round: the dead kev server answers
    # first and fails over to mock, so the switch is logged from kev
    assert decision_tab.set_chain(cfg, ["kev", "mock"]) == ["kev", "mock"]
    chain = build_decision_model(cfg, on_switch=switches.append)
    assert chain_names(chain) == ["kev", "mock"]
    chain.score(_request())
    assert chain.active_name == "mock"
    assert [(s.from_provider, s.to_provider, s.reason) for s in chain.switches] == [("kev", "mock", "transport")]


def _events(shell, timeout=1.0):
    """Every event the engine has sent so far."""
    import queue

    out = []
    while True:
        try:
            out.append(shell.events.get(timeout=timeout))
        except queue.Empty:
            return out


def test_the_chain_set_command_saves_and_announces_the_new_order():
    shell = Shell()
    shell.send(type="decision.chain.set", id=1, providers=["kev", "mock", "kev"])
    events = _events(shell)
    reply = next(e for e in events if e["type"] == "reply")
    assert reply["ok"] and reply["result"]["chain"] == ["kev", "mock"]
    assert shell.saved and shell.saved[-1].decision_provider == "kev" and shell.saved[-1].decision_fallback == "mock"
    assert {"type": "decision", "phase": "chain", "chain": ["kev", "mock"]} in events


def test_the_chain_set_command_refuses_an_unknown_provider():
    shell = Shell()
    shell.send(type="decision.chain.set", id=1, providers=["mock", "telepathy"])
    reply = shell.reply_to(1)
    assert not reply["ok"] and "unknown decision provider" in reply["error"]


# -- Test ----------------------------------------------------------------------


def test_the_test_button_reports_the_selected_candidate_confidence_and_latency():
    shell = Shell(cfg=Config(decision_provider="mock", model="m"))
    shell.send(type="decision.test", id=1, provider="mock")
    events = _events(shell)
    result = next(e for e in events if e["type"] == "reply")["result"]
    assert result["ok"] and result["provider"] == "mock"
    assert result["selected"] in ("continue", "cancel", "reobserve", "abstain")
    assert 0.0 <= result["confidence"] <= 1.0 and result["ms"] >= 0
    event = next(e for e in events if e["type"] == "decision")
    assert event["phase"] == "tested" and event["ok"] is True


def test_a_failed_test_is_reported_and_remembered_on_the_provider_row():
    cfg = Config(decision_provider="kev", decision_base_url="http://127.0.0.1:9", model="m")
    result = decision_tab.test_provider(cfg, "kev")
    assert result["ok"] is False and result["reason"] == "transport" and result["ms"] >= 0
    row = next(r for r in decision_tab.provider_rows(cfg) if r["id"] == "kev")
    assert row["status"] in ("server_stopped", "server_unhealthy")
    decision_tab.LAST.pop("kev", None)


# -- status rows ---------------------------------------------------------------


class _Sup:
    models_dir = ""

    def __init__(self, state, model="kev-4b", error=""):
        self._status = {"state": state, "model": model, "port": 8010, "restarts": 0, "error": error}

    def status(self):
        return self._status


@pytest.mark.parametrize(
    ("state", "badge"),
    [("running", "server_running"), ("starting", "server_starting"), ("restarting", "server_starting"), ("unhealthy", "server_unhealthy"), ("stopped", "server_stopped")],
)
def test_the_local_row_badge_follows_the_supervisor_state(state, badge):
    cfg = Config(decision_provider="kev", model="m")
    row = next(r for r in decision_tab.provider_rows(cfg, _Sup(state, error="died twice")) if r["id"] == "kev")
    assert row["status"] == badge and row["kind"] == "local"
    if state == "unhealthy":
        assert row["detail"] == "died twice"


def test_an_api_row_without_a_key_says_missing_key(monkeypatch):
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    monkeypatch.setattr(secrets, "get_key", lambda name: None)
    cfg = Config(decision_provider="typesafe", model="m")
    row = next(r for r in decision_tab.provider_rows(cfg) if r["id"] == "typesafe")
    assert row["has_key"] is False and row["status"] == "missing_key"


def test_an_api_row_whose_sdk_is_not_installed_says_so(monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "ts-test")
    decision_tab.note_failure("typesafe", "setup", "the TypeSafe SDK is not installed (pip install typesafe_sdk)")
    cfg = Config(decision_provider="typesafe", model="m")
    row = next(r for r in decision_tab.provider_rows(cfg) if r["id"] == "typesafe")
    assert row["status"] == "missing_sdk" and "not installed" in row["detail"]
    decision_tab.LAST.pop("typesafe", None)


def test_a_setup_failure_over_a_missing_key_variable_still_says_missing_key():
    decision_tab.note_failure("drex", "setup", "NACE_API_KEY is not set")
    cfg = Config(decision_provider="drex", model="m")
    row = next(r for r in decision_tab.provider_rows(cfg) if r["id"] == "drex")
    assert row["status"] == "missing_key"
    decision_tab.LAST.pop("drex", None)


def test_the_rows_follow_the_chain_positions():
    cfg = Config(decision_provider="kev", decision_fallback="mock,openjev", decision_base_url="http://127.0.0.1:9", model="m")
    rows = {r["id"]: r for r in decision_tab.provider_rows(cfg)}
    assert rows["kev"]["position"] == 1 and rows["mock"]["position"] == 2 and rows["openjev"]["position"] == 3
    assert rows["drex"]["in_chain"] is False and rows["drex"]["position"] == 0


# -- local models ------------------------------------------------------------


class _Model:
    def __init__(self, id, min_vram_gb, filename=""):
        self.id, self.label, self.kind, self.port, self.context = id, id.upper(), "llama", 8010, 8192
        self.min_vram_gb, self.filename = min_vram_gb, filename


def test_the_fits_badge_compares_min_vram_with_the_card(tmp_path):
    sup = _Sup("running")
    sup.models = [_Model("kev-4b", 4.5, "kev-4b.gguf"), _Model("kev-27b", 18.0, "kev-27b.gguf")]
    sup.models_dir = str(tmp_path)
    (tmp_path / "kev-4b.gguf").write_bytes(b"x")
    rows = {r["id"]: r for r in decision_tab.kev_models(sup, vram_gb=8.0)}
    assert rows["kev-4b"]["fits"] and rows["kev-4b"]["downloaded"] and rows["kev-4b"]["running"]
    assert rows["kev-27b"]["fits"] is False and rows["kev-27b"]["downloaded"] is False and rows["kev-27b"]["running"] is False


# -- downloads ---------------------------------------------------------------


class _Response:
    def __init__(self, body, status=200, length=None):
        self._stream = io.BytesIO(body)
        self.status = status
        self.headers = {"Content-Length": str(len(body) if length is None else length)}

    def read(self, n=-1):
        return self._stream.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _serve(monkeypatch, body):
    seen = {}

    def fake(request, timeout=60):
        seen["url"] = request.full_url
        seen["range"] = request.headers.get("Range")
        return _Response(body, 200)

    monkeypatch.setattr(decision_tab.urllib.request, "urlopen", fake)
    return seen


def test_a_good_download_is_kept_and_checked_by_sha256(monkeypatch, tmp_path):
    body = b"GGUF" + bytes(range(256)) * 4
    seen = _serve(monkeypatch, body)
    path = decision_tab.download_gguf("org/repo", "sub/model.gguf", tmp_path, sha256=hashlib.sha256(body).hexdigest())
    assert path == tmp_path / "model.gguf" and path.read_bytes() == body
    assert seen["url"] == "https://huggingface.co/org/repo/resolve/main/sub/model.gguf"
    assert [p.name for p in tmp_path.iterdir()] == ["model.gguf"]


def test_a_bad_or_truncated_download_is_rejected_and_deleted(monkeypatch, tmp_path):
    body = b"GGUF" + bytes(range(256))
    _serve(monkeypatch, body)
    with pytest.raises(ValueError, match="sha256 mismatch"):
        decision_tab.download_gguf("org/repo", "model.gguf", tmp_path, sha256="0" * 64)
    assert list(tmp_path.iterdir()) == []  # the .part file is gone, nothing to offer
    with pytest.raises(ValueError, match="sha256 mismatch"):
        decision_tab.download_gguf("org/repo", "model.gguf", tmp_path, sha256=hashlib.sha256(body[:-1]).hexdigest())


def test_a_part_file_is_resumed_with_a_range_request(monkeypatch, tmp_path):
    body = b"GGUF" + bytes(range(256)) * 4
    (tmp_path / "model.gguf.part").write_bytes(body[:1000])
    seen = {}

    def fake(request, timeout=60):
        seen["range"] = request.headers.get("Range")
        return _Response(body[1000:], status=206, length=len(body) - 1000)

    monkeypatch.setattr(decision_tab.urllib.request, "urlopen", fake)
    path = decision_tab.download_gguf("org/repo", "model.gguf", tmp_path, sha256=hashlib.sha256(body).hexdigest())
    assert seen["range"] == "bytes=1000-"
    assert path.read_bytes() == body


def test_a_download_that_was_cancelled_stops_and_keeps_its_part(monkeypatch, tmp_path):
    import threading

    body = b"GGUF" * 1000
    cancel = threading.Event()

    class _Slow(_Response):
        def read(self, n=-1):
            cancel.set()  # the user hits Cancel after the first block
            return super().read(n)

    monkeypatch.setattr(decision_tab.urllib.request, "urlopen", lambda request, timeout=60: _Slow(body))
    with pytest.raises(RuntimeError, match="cancelled"):
        decision_tab.download_gguf("org/repo", "model.gguf", tmp_path, cancel=cancel)
    assert [p.name for p in tmp_path.iterdir()] == ["model.gguf.part"]


def test_the_model_download_command_reports_progress_and_finishes(monkeypatch, tmp_path):
    import threading

    body = b"GGUF" * 500
    gate = threading.Event()  # holds the worker's first block until the test is listening

    class _Gated(_Response):
        def read(self, n=-1):
            gate.wait(30)
            return super().read(n)

    monkeypatch.setattr(decision_tab.urllib.request, "urlopen", lambda request, timeout=60: _Gated(body))
    cfg = Config(model="m", kev_models_dir=str(tmp_path))
    shell = Shell(cfg=cfg)
    shell.send(type="models.download", id=1, repo="org/repo", filename="model.gguf", sha256=hashlib.sha256(body).hexdigest())
    assert shell.reply_to(1)["ok"]
    # Release the worker only once the reply has been read: on a loaded Linux runner the download
    # used to finish before the first event was pulled, so states stayed empty and states[-1] raised.
    gate.set()
    states = []
    for _ in range(20):
        try:
            states.append(shell.next("download", timeout=5)["state"])
        except AssertionError:
            break
        if states[-1] == "done":
            break
    assert states, "the download reported no events"
    assert "downloading" in states and states[-1] == "done" and (tmp_path / "model.gguf").exists()


def test_the_model_download_command_reports_a_bad_checksum_as_an_error(monkeypatch, tmp_path):
    monkeypatch.setattr(decision_tab.urllib.request, "urlopen", lambda request, timeout=60: _Response(b"GGUFdata"))
    cfg = Config(model="m", kev_models_dir=str(tmp_path))
    shell = Shell(cfg=cfg)
    shell.send(type="models.download", id=1, repo="org/repo", filename="model.gguf", sha256="0" * 64)
    shell.reply_to(1)
    # Wait on the download itself, not on the event stream: the worker thread can emit its one
    # progress event and its final event before the reply is pulled, and reply_to() discards them
    # on the way to the reply (that made this test fail on a loaded Linux runner).
    download = shell.engine.downloads["org/repo/model.gguf"]
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and download.state not in ("error", "done", "cancelled"):
        time.sleep(0.02)
    assert download.state == "error" and "sha256 mismatch" in download.error
    finals = [event for event in shell.drain() if event["type"] == "download" and event["state"] == "error"]
    assert finals and "sha256 mismatch" in finals[-1]["error"]  # the shell was told, even if the reply drained it
    assert list(tmp_path.iterdir()) == []


def test_the_kev_download_command_fetches_the_model_row_gguf_under_its_own_name(monkeypatch, tmp_path):
    body = b"GGUF" * 200
    seen = _serve(monkeypatch, body)
    cfg = Config(model="m", kev_models_dir=str(tmp_path))
    shell = Shell(cfg=cfg)
    shell.send(type="kev.download", id=1, model="kev-4b")
    assert shell.reply_to(1)["ok"]
    download = shell.engine.downloads["turintech/Kev-4B-Artemis-GGUF/Kev-4B-Artemis-Q4_K_M.gguf"]
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and download.state not in ("error", "done", "cancelled"):
        time.sleep(0.02)
    assert download.state == "done", download.error
    # the repo's own file name is not the one the supervisor looks for: it lands as the spec's
    assert seen["url"] == "https://huggingface.co/turintech/Kev-4B-Artemis-GGUF/resolve/main/Kev-4B-Artemis-Q4_K_M.gguf"
    assert (tmp_path / "kev-4b-artemis-q4_k_m.gguf").read_bytes() == body


def test_a_local_model_with_no_gguf_to_download_is_refused(monkeypatch):
    shell = Shell(cfg=Config(model="m"))
    shell.send(type="kev.download", id=1, model="cua-s1")
    reply = shell.reply_to(1)
    assert not reply["ok"] and "no GGUF to download" in reply["error"]


def test_every_local_gguf_model_offers_a_download_from_hugging_face():
    from jevdive.kev_servers import DEFAULT_MODELS

    for spec in DEFAULT_MODELS:
        if spec.kind == "llama":
            assert spec.repo and spec.repo_file and spec.filename, spec.id
        else:
            assert not spec.repo_file, spec.id


# -- keys --------------------------------------------------------------------


def test_a_key_goes_to_the_credential_store_and_never_to_config_json(monkeypatch):
    stored = {}
    monkeypatch.setattr(secrets, "set_key", lambda name, key: stored.__setitem__(name, key) or True)
    shell = Shell()
    shell.send(type="key.set", id=1, provider="typesafe", api_key="sk-live-secret")
    reply = shell.reply_to(1)
    assert reply["ok"] and reply["result"] == {"provider": "typesafe", "has_key": True}
    assert stored == {"typesafe": "sk-live-secret"}
    assert shell.saved == []  # setting a key does not even save the config


def test_saving_the_config_writes_no_api_key(monkeypatch, tmp_path):
    stored = {}
    monkeypatch.setattr(secrets, "set_key", lambda name, key: stored.__setitem__(name, key) or True)
    shell = Shell()
    shell.send(type="key.set", id=1, provider="drex", api_key="sk-drex-secret")
    shell.reply_to(1)

    cfg = Config(model="m", api_key="sk-llm-secret", stt_api_key="sk-stt-secret", decision_provider="drex")
    path = save_config(cfg, tmp_path / "config.json")
    text = path.read_text(encoding="utf-8")
    assert "sk-llm-secret" not in text and "sk-stt-secret" not in text and "sk-drex-secret" not in text
    assert "api_key" not in json.loads(text)


def test_key_set_refuses_a_provider_that_has_no_key_and_accepts_huggingface(monkeypatch):
    stored = {}
    monkeypatch.setattr(secrets, "set_key", lambda name, key: stored.__setitem__(name, key) or True)
    shell = Shell()
    shell.send(type="key.set", id=1, provider="telepathy", api_key="x")
    assert "no key is kept" in shell.reply_to(1)["error"]
    shell.send(type="key.set", id=2, provider="huggingface", api_key="hf_abc")
    assert shell.reply_to(2)["ok"] and stored == {"huggingface": "hf_abc"}

    shell.send(type="key.set", id=3, provider="huggingface", api_key="")
    assert shell.reply_to(3)["result"] == {"provider": "huggingface", "has_key": False}
    assert stored == {"huggingface": ""}
