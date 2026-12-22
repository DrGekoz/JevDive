import json
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from conftest import FakeTime, make_shot

from jevdive.agent import Agent
from jevdive.bridges import BACKENDS, CliClient, parse_reply
from jevdive.config import Config
from jevdive.llm import make_client
from jevdive.tools import ToolBox


class FakeCli:
    """Stands in for a vendor CLI: records what it was given, prints scripted replies."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.seen = []

    def __call__(self, argv, stdin, cwd: Path):
        images = [a for a in argv if a.endswith(".jpg")]
        self.seen.append({
            "argv": argv,
            "prompt": (cwd / "prompt.txt").read_text(encoding="utf-8"),
            "image_bytes": Path(images[0]).read_bytes()[:3] if images else None,
        })
        return self.replies.pop(0)


def run_agent(backend_name, replies, executor):
    cli = FakeCli(replies)
    time = FakeTime()
    box = ToolBox(executor, capture=make_shot, sleep=time.sleep, clock=time.clock)
    agent = Agent(CliClient(BACKENDS[backend_name], run=cli), None, box)
    return agent.run("open the compose window"), cli


def test_cli_model_drives_the_agent(executor):
    click = json.dumps({"say": "", "calls": [{"name": "click", "arguments_json": json.dumps({"x": 10, "y": 20})}]})
    answer, cli = run_agent("opencode", [click, json.dumps({"say": "Compose is open.", "calls": []})], executor)

    assert answer == "Compose is open."
    assert executor.calls == [("click", 20, 40, "left", 1)]  # screenshot scale 2.0
    first = cli.seen[0]
    assert first["image_bytes"] == b"\xff\xd8\xff"  # the screen goes along as a real JPEG
    assert "open the compose window" in first["prompt"]
    assert "- click:" in first["prompt"]
    assert "YOU CALLED: click" in cli.seen[1]["prompt"]  # the next turn sees what it did


def test_json_wrapped_in_prose_or_fences(executor):
    fenced = 'Sure.\n```json\n{"say": "", "calls": [{"name": "press_keys", "arguments_json": "{\\"keys\\": [\\"ctrl\\", \\"n\\"]}"}]}\n```'
    answer, _ = run_agent("opencode", [fenced, "All done, no JSON here."], executor)
    assert executor.calls == [("press", ("ctrl", "n"))]
    assert answer == "All done, no JSON here."


def test_a_reply_can_say_its_actions_finish_the_task():
    finished = parse_reply('{"say": "Opened it.", "calls": [{"name": "click", "arguments_json": "{}"}], "done": true}')
    assert finished.done is True
    assert parse_reply('{"say": "Looking.", "calls": []}').done is False  # older replies without the field


def test_a_cli_that_fails_quietly_is_an_error_not_a_finished_task(executor):
    # What OpenCode does when its sign-in has expired: exit code 0, nothing on stdout, the reason on stderr.
    script = r"import sys; sys.stderr.write('\x1b[0m> build\n\n\x1b[91mError: \x1b[0mToken refresh failed: 401\n')"
    backend = replace(BACKENDS["opencode"], argv=lambda *_: [sys.executable, "-c", script])
    agent = Agent(CliClient(backend), None, ToolBox(executor, capture=make_shot, sleep=lambda s: None))

    with pytest.raises(RuntimeError, match=r"gave no answer: > build \| Error: Token refresh failed: 401$"):
        agent.run("open my email")


def locked_temp_dir(monkeypatch, tmp_path):
    # What Windows raises when a leftover CLI process still holds the temp
    # directory: cleanup fails with WinError 32 (a PermissionError). The
    # stubbed cleanup leaves the directory behind, so create it under
    # tmp_path where pytest's retention cleanup can reclaim it.
    def rmtree(*args, **kwargs):
        raise PermissionError("[WinError 32] The process cannot access the file")

    monkeypatch.setattr("jevdive.bridges.shutil.rmtree", rmtree)
    monkeypatch.setattr("jevdive.bridges.tempfile.tempdir", str(tmp_path))


def test_a_locked_temp_dir_does_not_lose_the_reply(monkeypatch, tmp_path):
    locked_temp_dir(monkeypatch, tmp_path)
    reply = json.dumps({"say": "Done.", "calls": [], "done": True})
    client = CliClient(BACKENDS["opencode"], run=lambda argv, stdin, cwd: reply)

    result = client.create(None, [{"role": "user", "content": "open my email"}])

    assert result.choices[0].message.content == "Done."


def test_a_locked_temp_dir_does_not_mask_the_real_error(monkeypatch, tmp_path):
    locked_temp_dir(monkeypatch, tmp_path)

    def run(argv, stdin, cwd):
        raise RuntimeError("opencode gave no answer in 120 s")

    client = CliClient(BACKENDS["opencode"], run=run)

    with pytest.raises(RuntimeError, match="gave no answer in 120 s"):
        client.create(None, [{"role": "user", "content": "open my email"}])


def test_subscription_provider_needs_no_key_or_model():
    cfg = Config(provider="chatgpt")
    _, model, _ = cfg.resolve()
    assert model == ""
    from jevdive.codex_server import CodexClient

    assert isinstance(make_client(cfg), CodexClient)  # warm app-server, started on first use
    assert isinstance(make_client(Config(provider="opencode")), CliClient)
