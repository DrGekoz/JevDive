import json

import pytest

from conftest import FakeExecutor, make_shot
from jevdive.agent import Agent
import queue
import threading

from jevdive.codex_server import AppServer, CodexClient, lean_flags
from jevdive.tools import ToolBox


class FakeServer:
    """Stands in for `codex app-server`: records what JevDive sends, plays back replies."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.threads = []
        self.turns = []
        self.closed = False

    def call(self, method, params):
        assert method == "thread/start"
        self.threads.append(params)
        return {"thread": {"id": f"t{len(self.threads)}"}}

    def stream(self, params):
        self.turns.append(params)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        for i in range(0, len(reply), 7):  # in pieces, the way the model writes it
            yield reply[i:i + 7]

    def close(self):
        self.closed = True


def click(x, y):
    return json.dumps({"say": "", "calls": [{"name": "click", "arguments_json": json.dumps({"x": x, "y": y})}]})


def make(servers):
    client = CodexClient(connect=lambda: servers.pop(0))
    executor = FakeExecutor()
    box = ToolBox(executor, capture=make_shot, sleep=lambda s: None)
    return Agent(client, "", box, settle_seconds=0), executor


def texts(turn):
    return " ".join(p["text"] for p in turn["input"] if p["type"] == "text")


def test_steps_share_one_thread_and_send_only_whats_new():
    server = FakeServer([click(10, 20), json.dumps({"say": "Done.", "calls": []})])
    agent, executor = make([server])
    assert agent.run("press the button") == "Done."
    assert executor.calls[0][:3] == ("click", 20, 40)

    assert len(server.threads) == 1
    instructions = server.threads[0]["baseInstructions"]
    assert "- click:" in instructions and "arguments_json" in instructions
    first, second = server.turns
    assert first["threadId"] == second["threadId"] == "t1"
    assert "press the button" in texts(first)
    assert first["input"][-1]["type"] == "image" and first["input"][-1]["url"].startswith("data:image/jpeg")
    assert "RESULT" in texts(second) and "press the button" not in texts(second)
    assert second["input"][-1]["type"] == "image"


def test_new_chat_starts_a_new_thread():
    server = FakeServer([json.dumps({"say": "Hi.", "calls": []}), json.dumps({"say": "Hello again.", "calls": []})])
    agent, _ = make([server])
    agent.run("hi")
    agent.reset()
    agent.run("hi again")
    assert [t["threadId"] for t in server.turns] == ["t1", "t2"]


def test_a_failed_turn_is_reported_and_the_next_step_starts_clean():
    broken = FakeServer([RuntimeError("ChatGPT: usage limit reached")])
    fresh = FakeServer([json.dumps({"say": "Back.", "calls": []})])
    agent, _ = make([broken, fresh])
    with pytest.raises(RuntimeError, match="usage limit"):
        agent.run("first")
    assert broken.closed
    assert agent.run("second") == "Back."
    assert len(fresh.threads) == 1


@pytest.mark.parametrize("url", ["https://example.com/a.png", "file:///C:/secret.png"])
def test_only_screenshots_are_attached_never_links(url):
    server = FakeServer([json.dumps({"say": "ok", "calls": []})])
    client = CodexClient(connect=lambda: server)
    message = {"role": "user", "content": [{"type": "text", "text": "look"}, {"type": "image_url", "image_url": {"url": url}}]}
    client.chat.completions.create(model=None, messages=[{"role": "system", "content": "s"}, message], tools=[])
    assert [p["type"] for p in server.turns[0]["input"]] == ["text"]


def test_the_conversation_can_start_before_the_first_task():
    server = FakeServer([json.dumps({"say": "Hi.", "calls": []})])
    agent, _ = make([server])
    agent.client.warm(agent.model, agent.messages, agent.toolbox.schemas())
    assert len(server.threads) == 1  # started while idle
    assert agent.run("hello") == "Hi."
    assert len(server.threads) == 1  # the first task did not wait for another
    assert "hello" in texts(server.turns[0])



def test_a_new_chat_gets_its_conversation_before_its_first_task():
    server = FakeServer([json.dumps({"say": "Hi.", "calls": []}), json.dumps({"say": "Hello again.", "calls": []})])
    agent, _ = make([server])
    agent.run("hi")
    agent.reset()
    agent.client.warm(agent.model, agent.messages, agent.toolbox.schemas())
    assert len(server.threads) == 2  # started while idle
    agent.run("hi again")
    assert len(server.threads) == 2
    assert [t["threadId"] for t in server.turns] == ["t1", "t2"]
    agent.client.warm(agent.model, agent.messages, agent.toolbox.schemas())
    assert len(server.threads) == 2  # warming mid-chat keeps the conversation


class WatchedServer(FakeServer):
    """Notes what the executor had done each time the reply goes on."""

    def __init__(self, replies, executor_calls):
        super().__init__(replies)
        self.seen = executor_calls
        self.done_when_piece = []

    def stream(self, params):
        for piece in super().stream(params):
            self.done_when_piece.append(len(self.seen))
            yield piece


def test_each_action_runs_while_the_model_is_still_writing_the_rest():
    reply = json.dumps({"say": "", "calls": [
        {"name": "click", "arguments_json": json.dumps({"x": 10, "y": 20})},
        {"name": "type_text", "arguments_json": json.dumps({"text": "a long sentence for the model to write out"})},
    ], "done": True})
    executor = FakeExecutor()
    server = WatchedServer([reply], executor.calls)
    client = CodexClient(connect=lambda: server)
    agent = Agent(client, "", ToolBox(executor, capture=make_shot, sleep=lambda s: None), settle_seconds=0)
    assert agent.run("click then type") == "Done."
    assert [c[0] for c in executor.calls][:2] == ["click", "type"]
    clicked_at = server.done_when_piece.index(1)  # the first piece that came after the click had run
    assert clicked_at < len(server.done_when_piece) - 3  # with the typing still being written
    assert len(server.turns) == 1  # "done" ended the task with no checking turn


def test_a_reply_that_is_not_bare_json_still_works():
    fenced = "```json\n" + json.dumps({"say": "Hi there.", "calls": [], "done": False}) + "\n```"
    agent, _ = make([FakeServer([fenced])])
    assert agent.run("hi") == "Hi there."


def test_a_plain_request_gets_the_whole_reply():
    server = FakeServer([click(1, 2)])
    client = CodexClient(connect=lambda: server)
    reply = client.chat.completions.create(model=None, messages=[{"role": "user", "content": "ping"}])
    call = reply.choices[0].message.tool_calls[0]
    assert call.function.name == "click" and json.loads(call.function.arguments) == {"x": 1, "y": 2}


def bare_server(messages):
    """An AppServer with no process behind it: `messages` are what codex would print."""
    server = AppServer.__new__(AppServer)
    server.inbox, server.next_id, server.lock, server.sent = queue.Queue(), 0, threading.Lock(), []
    server._send = server.sent.append
    for m in messages:
        server.inbox.put(m)
    return server


def test_stopping_mid_reply_interrupts_the_turn_and_waits_for_it_to_end():
    server = bare_server([
        {"id": 1, "result": {"turn": {"id": "turn-1"}}},
        {"method": "item/agentMessage/delta", "params": {"delta": '{"say":'}},
        {"method": "item/agentMessage/delta", "params": {"delta": '"hi"'}},
        {"id": 2, "result": {}},
        {"method": "turn/completed", "params": {"turn": {"status": "interrupted"}}},
    ])
    pieces = server.stream({"threadId": "t1", "input": []})
    assert next(pieces) == '{"say":'
    pieces.close()
    assert [m.get("method") for m in server.sent] == ["turn/start", "turn/interrupt"]
    assert server.sent[1]["params"] == {"threadId": "t1", "turnId": "turn-1"}
    assert server.inbox.empty()  # read up to the end of the turn: the next one starts clean


def test_a_reply_missing_from_the_deltas_comes_from_the_finished_message():
    server = bare_server([
        {"id": 1, "result": {"turn": {"id": "turn-1"}}},
        {"method": "item/agentMessage/delta", "params": {"delta": '{"say":"h'}},
        {"method": "item/completed", "params": {"item": {"type": "agentMessage", "text": '{"say":"hi"}'}}},
        {"method": "turn/completed", "params": {"turn": {"status": "completed"}}},
    ])
    assert "".join(server.stream({"threadId": "t1", "input": []})) == '{"say":"hi"}'
    assert [m.get("method") for m in server.sent] == ["turn/start"]

FEATURES = """apps                       stable             true
plugins                    stable             true
view_image                 stable             true
memories                   removed            false
skip_host_skill_discovery  under development  false
"""


def test_the_server_starts_without_mcp_servers_or_unused_features():
    asked = []

    def codex(exe, *args):
        asked.append(args)
        if args == ("features", "list"):
            return FEATURES
        return json.dumps([
            {"name": "node_repl", "enabled": True},
            {"name": "already_off", "enabled": False},
            {"name": "bad name; rm", "enabled": True},
        ])

    flags = lean_flags("codex", run=codex)
    pairs = list(zip(flags[::2], flags[1::2]))
    assert ("--disable", "apps") in pairs and ("--disable", "view_image") in pairs
    assert ("--disable", "memories") not in pairs  # removed in this Codex: naming it would fail the start
    assert ("--enable", "skip_host_skill_discovery") in pairs
    assert ("-c", "skills.include_instructions=false") in pairs
    assert ("-c", "mcp_servers.node_repl.enabled=false") in pairs
    assert not any("already_off" in f or "bad name" in f for f in flags)
    assert asked[1][-3:] == ("mcp", "list", "--json") and "--disable" in asked[1]  # listed with plugins off


def test_a_codex_that_cannot_list_starts_with_the_skill_switch_only():
    assert lean_flags("codex", run=lambda exe, *args: "") == ["-c", "skills.include_instructions=false"]
