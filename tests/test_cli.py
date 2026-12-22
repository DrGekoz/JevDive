import sys
from types import SimpleNamespace

import pytest

from conftest import make_shot
from jevdive.bridges import BACKENDS, CliClient
from jevdive.cli import main
from jevdive.codex_server import CodexClient
from jevdive.config import load_config

PONG = '{"say": "pong", "calls": []}'


class FakeServer:
    """Stands in for `codex app-server`."""

    closed = False

    def call(self, method, params):
        return {"thread": {"id": "t1"}}

    def stream(self, params):
        yield PONG

    def close(self):
        self.closed = True


@pytest.fixture(autouse=True)
def own_machine(monkeypatch, tmp_path):
    """A config folder of its own, and no real screen or mouse."""
    monkeypatch.setenv("JEVDIVE_HOME", str(tmp_path))
    for var in ("JEVDIVE_PROVIDER", "JEVDIVE_MODEL", "JEVDIVE_BASE_URL", "JEVDIVE_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr("jevdive.screen.capture", lambda *a: make_shot())
    monkeypatch.setattr("jevdive.screen.enable_dpi_awareness", lambda: None)
    monkeypatch.setitem(sys.modules, "pyautogui", SimpleNamespace(size=lambda: (100, 50)))


def installed(monkeypatch, *exes):
    monkeypatch.setattr("jevdive.bridges.shutil.which", lambda exe: f"/bin/{exe}" if exe in exes else None)


@pytest.mark.parametrize("provider", sorted(BACKENDS))
def test_init_accepts_a_plan_and_says_how_to_sign_in(provider, capsys):
    assert main(["init", "--provider", provider]) == 0
    assert load_config().provider == provider
    out = capsys.readouterr().out
    assert BACKENDS[provider].sign_in in out
    assert "environment variable" not in out


def test_init_still_names_the_key_variable_for_an_api_provider(capsys):
    assert main(["init", "--provider", "gemini"]) == 0
    assert "GEMINI_API_KEY" in capsys.readouterr().out


def test_init_mentions_the_free_key_for_a_provider_that_has_one(capsys):
    assert main(["init", "--provider", "nvidia"]) == 0
    out = capsys.readouterr().out
    assert "NVIDIA_API_KEY" in out
    assert "build.nvidia.com" in out  # where to get a free key
    assert "No key yet?" in out


def test_init_does_not_promise_a_free_tier_where_there_is_none(capsys):
    assert main(["init", "--provider", "openai"]) == 0
    assert "No key yet?" not in capsys.readouterr().out


def test_init_keeps_a_custom_endpoint_and_its_model():
    assert main(["init", "--provider", "acme", "--base-url", "https://api.acme.example/v1", "--model", "acme-v1"]) == 0
    cfg = load_config()
    assert (cfg.provider, cfg.base_url, cfg.model) == ("acme", "https://api.acme.example/v1", "acme-v1")


def test_doctor_pings_a_plan_through_its_cli(monkeypatch, capsys):
    installed(monkeypatch, "opencode")
    monkeypatch.setattr("jevdive.llm.make_client",
                        lambda cfg: CliClient(BACKENDS["opencode"], run=lambda argv, stdin, cwd: PONG))
    main(["init", "--provider", "opencode"])
    assert main(["doctor", "--ping"]) == 0
    assert "model responds  (pong)" in capsys.readouterr().out


def test_doctor_fails_when_the_cli_answers_nothing(monkeypatch, capsys):
    # OpenCode exits with 0 and prints nothing when its sign-in has expired
    installed(monkeypatch, "opencode")
    monkeypatch.setattr("jevdive.llm.make_client",
                        lambda cfg: CliClient(BACKENDS["opencode"], run=lambda argv, stdin, cwd: ""))
    main(["init", "--provider", "opencode"])
    assert main(["doctor", "--ping"]) == 1
    assert "opencode sent an empty reply" in capsys.readouterr().out


def test_doctor_pings_the_chatgpt_plan_and_closes_its_server(monkeypatch, capsys):
    installed(monkeypatch, "codex")
    server = FakeServer()
    monkeypatch.setattr("jevdive.llm.make_client", lambda cfg: CodexClient(connect=lambda: server))
    main(["init", "--provider", "chatgpt"])
    assert main(["doctor", "--ping"]) == 0
    assert "model responds  (pong)" in capsys.readouterr().out
    assert server.closed  # nothing is left running after the check


def test_doctor_says_when_the_plan_s_cli_is_missing(monkeypatch, capsys):
    installed(monkeypatch)
    main(["init", "--provider", "chatgpt"])
    assert main(["doctor"]) == 1
    assert "codex is not installed" in capsys.readouterr().out
