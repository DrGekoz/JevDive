"""Composer regressions at the CLI boundary, without starting a vendor process."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Iterator

import pytest

from jevdive import bridges, codex_server, composer
from jevdive.config import PRESETS, Config
from jevdive.decision.fallback import Switch, classify
from jevdive.decision.openjev import OpenJevError

CLI_PROVIDERS = ("chatgpt", "opencode", "gemini-cli")
IMAGE_URL = "data:image/jpeg;base64,/9j/"


def messages(*, image: bool = False) -> list[dict]:
    return [
        {"role": "system", "content": "Write plain text only."},
        {"role": "user", "content": "A subject for an email."},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "Keep it short."},
                {"type": "image_url", "image_url": {"url": IMAGE_URL}},
            ] if image else "Keep it short.",
        },
    ]


def fake_client(*, text: str) -> SimpleNamespace:
    def create(**_: object) -> SimpleNamespace:
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))])

    return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))


@pytest.mark.parametrize("provider", CLI_PROVIDERS)
def test_cli_resolves_without_an_api_endpoint(provider: str) -> None:
    cfg = Config(provider="openai", model="api-model")
    assert composer.resolve_named(cfg, provider) == ("", "", "cli")
    cfg.provider, cfg.model = provider, "configured-model"
    assert composer.resolve_named(cfg, provider) == ("", "configured-model", "cli")
    assert composer.resolve_named(cfg, provider, "chain-model") == ("", "chain-model", "cli")


def test_text_chain_accepts_cli_providers_with_an_explicit_or_default_model() -> None:
    cfg = Config(provider="openai")
    assert composer.chain_choices(cfg) == [*PRESETS, *CLI_PROVIDERS]
    assert composer.set_chain(cfg, ["chatgpt=gpt-5", "opencode", "gemini-cli"]) == ["openai", *CLI_PROVIDERS]
    assert cfg.llm_chain == "chatgpt=gpt-5,opencode,gemini-cli"


@pytest.mark.parametrize("provider", CLI_PROVIDERS)
def test_make_client_routes_cli_providers_to_the_text_bridge(provider: str) -> None:
    cfg = Config(provider=provider, model="")
    client, model = composer.make_client(cfg, provider)
    assert isinstance(client, bridges.TextClient)
    assert client.backend is bridges.BACKENDS[provider]
    assert model == ""
    cfg.model = "configured-model"
    assert composer.make_client(cfg, provider)[1] == "configured-model"
    assert composer.make_client(cfg, provider, "chain-model")[1] == "chain-model"


def test_compose_reports_the_chatgpt_reply(monkeypatch: pytest.MonkeyPatch) -> None:
    def make_client(cfg: Config, provider: str, model: str) -> tuple[SimpleNamespace, str]:
        assert (provider, model) == ("chatgpt", "gpt-5")
        return fake_client(text="Draft subject"), model

    monkeypatch.setattr(composer, "make_client", make_client)
    result = composer.compose(Config(provider="chatgpt", model="gpt-5"), "Write a subject")
    assert (result["text"], result["provider"], result["model"]) == ("Draft subject", "chatgpt", "gpt-5")
    assert result["switches"] == []


@pytest.mark.parametrize("provider,exe", [("opencode", "opencode"), ("gemini-cli", "gemini")])
@pytest.mark.parametrize("image", [False, True])
def test_text_bridge_passes_prompt_model_and_optional_image_to_cli(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, provider: str, exe: str, image: bool,
) -> None:
    calls: list[tuple[list[str], str, Path]] = []

    def run(argv: list[str], stdin: str, cwd: Path) -> str:
        calls.append((argv, stdin, cwd))
        assert (cwd / "prompt.txt").read_text(encoding="utf-8") == stdin
        screen = cwd / "screen.jpg"
        if image:
            assert screen.read_bytes() == b"\xff\xd8\xff"
        else:
            assert not screen.exists()
        return "  the text\n"

    monkeypatch.setattr(bridges.CliBackend, "path", lambda self: None)
    monkeypatch.setattr(bridges.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(bridges, "run_cli", run)
    client = bridges.TextClient(bridges.BACKENDS[provider])
    reply = client.chat.completions.create(
        model="vendor-model", messages=messages(image=image), max_tokens=400, temperature=0.4,
    )
    assert reply.choices[0].message.content == "the text"
    assert reply.model == "vendor-model"
    [(argv, stdin, cwd)] = calls
    assert argv[0] == exe and argv[argv.index("-m") + 1] == "vendor-model"
    if provider == "opencode":
        assert str(cwd / "prompt.txt") in argv
        assert (str(cwd / "screen.jpg") in argv) == image
    else:
        assert "@prompt.txt" in argv[2]
        assert ("@screen.jpg" in argv[2]) == image
    assert "Write plain text only." in stdin and "A subject for an email." in stdin and "Keep it short." in stdin
    assert bridges.REPLY_RULES not in stdin
    assert cwd.parent == tmp_path and cwd.name.startswith("jevdive-") and not cwd.exists()


class FakeRpc:
    def __init__(self, chunks: tuple[str, ...] = ("hel", "lo")) -> None:
        self.chunks = chunks
        self.calls: list[tuple[str, dict]] = []
        self.turns: list[dict] = []
        self.closed = False

    def call(self, method: str, params: dict) -> dict:
        self.calls.append((method, params))
        return {"thread": {"id": f"t{len(self.calls)}"}}

    def stream(self, params: dict) -> Iterator[str]:
        self.turns.append(params)
        yield from self.chunks

    def close(self) -> None:
        self.closed = True


def test_chatgpt_reuses_one_server_but_starts_a_clean_thread_for_each_call(monkeypatch: pytest.MonkeyPatch) -> None:
    rpc = FakeRpc()
    connections: list[FakeRpc] = []

    def connect() -> FakeRpc:
        connections.append(rpc)
        return rpc

    monkeypatch.setattr(bridges, "_text_rpc", None)
    monkeypatch.setattr(codex_server, "AppServer", connect)
    for model in ("gpt-5", None):
        client = bridges.TextClient(bridges.BACKENDS["chatgpt"])
        reply = client.chat.completions.create(model=model, messages=messages(image=True))
        assert reply.choices[0].message.content == "hello" and reply.model == model
    assert connections == [rpc] and not rpc.closed
    assert rpc.calls == [("thread/start", {
        "ephemeral": True, "sandbox": "read-only", "approvalPolicy": "never", "model": model,
        "cwd": bridges.tempfile.gettempdir(), "baseInstructions": "Write plain text only.",
    }) for model in ("gpt-5", None)]
    assert rpc.turns == [{
        "threadId": thread,
        "input": [
            {"type": "text", "text": "USER: A subject for an email.\nUSER: Keep it short. [screenshot]"},
            {"type": "image", "url": IMAGE_URL},
        ],
    } for thread in ("t1", "t2")]


def test_chatgpt_closes_an_empty_server_and_reconnects_on_the_next_call(monkeypatch: pytest.MonkeyPatch) -> None:
    first, second = FakeRpc(chunks=()), FakeRpc()
    servers = iter((first, second))
    monkeypatch.setattr(bridges, "_text_rpc", None)
    monkeypatch.setattr(codex_server, "AppServer", lambda: next(servers))
    create = bridges.TextClient(bridges.BACKENDS["chatgpt"]).chat.completions.create
    with pytest.raises(RuntimeError, match="^ChatGPT gave no text$"):
        create(messages=messages())
    assert first.closed
    assert create(messages=messages()).choices[0].message.content == "hello"
    assert not second.closed


@pytest.mark.parametrize(("message", "reason"), [
    ("codex is not installed", "setup"),
    ("codex gave no answer in 120 s", "timeout"),
    ("vendor request timed out", "timeout"),
    ("vendor failure: sign-in expired", "transport"),
])
def test_cli_runtime_errors_have_a_fallback_reason(message: str, reason: str) -> None:
    error = composer.classified(RuntimeError(message))
    assert isinstance(error, OpenJevError) and error.code == reason
    assert str(error) == message and classify(error) == reason


def test_chatgpt_closes_a_server_that_fails_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    process = SimpleNamespace(stdout=())
    closed: list[object] = []

    def no_answer(self: codex_server.AppServer, method: str, params: dict, timeout: float) -> dict:
        assert method == "initialize"
        raise RuntimeError("ChatGPT gave no answer in 60 s")

    monkeypatch.setattr(codex_server.shutil, "which", lambda name: "codex")
    monkeypatch.setattr(codex_server, "lean_flags", lambda exe: [])
    monkeypatch.setattr(codex_server.subprocess, "Popen", lambda *args, **kwargs: process)
    monkeypatch.setattr(codex_server.AppServer, "call", no_answer)
    monkeypatch.setattr(codex_server.AppServer, "close", lambda self: closed.append(self.proc))
    monkeypatch.setattr(bridges, "_text_rpc", None)
    client = bridges.TextClient(bridges.BACKENDS["chatgpt"])
    with pytest.raises(RuntimeError, match="ChatGPT gave no answer in 60 s"):
        client.chat.completions.create(messages=messages())
    assert closed == [process]


def test_compose_fails_over_from_chatgpt_on_a_cli_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    class TimeoutRpc(FakeRpc):
        def stream(self, params: dict) -> Iterator[str]:
            raise RuntimeError("codex gave no answer in 120 s")

    rpc = TimeoutRpc()
    monkeypatch.setattr(bridges, "_text_rpc", None)
    monkeypatch.setattr(codex_server, "AppServer", lambda: rpc)
    real_make_client = composer.make_client

    def make_client(cfg: Config, provider: str, model: str) -> tuple[object, str]:
        if provider == "openai":
            return fake_client(text="second"), model
        return real_make_client(cfg, provider, model)

    monkeypatch.setattr(composer, "make_client", make_client)
    switches: list[Switch] = []
    cfg = Config(provider="chatgpt", llm_chain="openai=gpt-5")
    result = composer.compose(cfg, "Write a subject", on_switch=switches.append)
    assert (result["text"], result["provider"]) == ("second", "openai")
    assert rpc.closed
    [switch] = switches
    assert (switch.from_provider, switch.to_provider, switch.reason) == ("chatgpt", "openai", "timeout")
    assert result["switches"] == [switch.to_wire()]
