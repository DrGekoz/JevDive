import json
import logging
import re
from types import SimpleNamespace

from conftest import FakeClient, FakeTime, make_shot, reply, tool_call

from jevdive.agent import Agent
from jevdive.tools import ToolBox


def _images(request) -> int:
    return sum(p.get("type") == "image_url" for m in request["messages"] if isinstance(m.get("content"), list)
               for p in m["content"])


def make_agent(client, executor, overlay=None, **kw):
    shots = []

    def capture():
        shots.append(make_shot())
        return shots[-1]

    time = FakeTime()
    box = ToolBox(executor, capture=capture, overlay=overlay, sleep=time.sleep, clock=time.clock)
    return Agent(client, "test-model", box, **kw), shots


def test_answers_without_tools(executor):
    client = FakeClient([reply("Hello!")])
    agent, shots = make_agent(client, executor)
    assert agent.run("hi") == "Hello!"
    assert len(shots) == 1  # the first message carries a screenshot
    first = client.requests[0]["messages"][1]["content"]
    assert any(p["type"] == "image_url" for p in first)


def test_clicks_in_real_pixels_and_looks_again(executor):
    client = FakeClient(
        [
            reply(calls=[tool_call("c1", "click", json.dumps({"x": 10, "y": 20}))]),
            reply("Clicked it."),
        ]
    )
    agent, shots = make_agent(client, executor)
    assert agent.run("click the thing") == "Clicked it."
    assert executor.calls == [("click", 20, 40, "left", 1)]  # scale 2.0
    assert _images(client.requests[1]) == 2  # the first look, and an automatic one after acting
    second = client.requests[1]["messages"]
    assert second[-2] == {"role": "tool", "tool_call_id": "c1", "content": "click at (10, 20)."}
    assert second[-1]["role"] == "user"


def test_several_actions_in_one_turn(executor):
    calls = [
        tool_call("a", "click", '{"x": 1, "y": 1}'),
        tool_call("b", "type_text", '{"text": "hello"}'),
        tool_call("c", "press_keys", '{"keys": ["enter"]}'),
    ]
    client = FakeClient([reply(calls=calls), reply("Done")])
    agent, shots = make_agent(client, executor)
    agent.run("search hello")
    assert [c[0] for c in executor.calls] == ["click", "type", "press"]
    assert _images(client.requests[1]) == 2  # one look after the whole batch, not one per action


def test_sensitive_action_declined(executor):
    client = FakeClient(
        [
            reply(calls=[tool_call("s", "click", '{"x": 5, "y": 5, "sensitive": true, "reason": "send"}')]),
            reply("OK, I won't send it."),
        ]
    )
    asked = []
    agent, _ = make_agent(client, executor, confirm=lambda d: asked.append(d) or False)
    agent.run("send it")
    assert executor.calls == []
    assert "send" in asked[0]
    tool_msg = [m for m in client.requests[1]["messages"] if m.get("role") == "tool"][0]
    assert "declined" in tool_msg["content"]


def test_review_shows_where_the_click_would_land(executor, overlay):
    client = FakeClient([reply(calls=[tool_call("s", "click", '{"x": 5, "y": 6, "sensitive": true, "reason": "send"}')]),
                         reply("ok")])
    seen = []
    agent, _ = make_agent(client, executor, overlay, confirm=lambda d: seen.extend(overlay.calls) or True)
    agent.run("send it")
    assert seen == [("point", 10, 12, "send")]  # on screen before the user decides
    assert executor.calls == [("click", 10, 12, "left", 1)]


def test_sensitive_action_without_confirm_is_refused(executor):
    client = FakeClient([reply(calls=[tool_call("s", "press_keys", '{"keys": ["shift", "delete"]}')]), reply("ok")])
    agent, _ = make_agent(client, executor)
    agent.run("delete forever")
    assert executor.calls == []


def test_bad_arguments_reported_to_model(executor):
    client = FakeClient([reply(calls=[tool_call("x", "click", "{not json")]), reply("sorry")])
    agent, _ = make_agent(client, executor)
    agent.run("go")
    tool_msg = [m for m in client.requests[1]["messages"] if m.get("role") == "tool"][0]
    assert tool_msg["content"].startswith("Error: bad arguments")


def test_actions_marked_done_finish_the_task_without_another_look(executor):
    client = FakeClient([reply("Opened it.", calls=[tool_call("a", "click", '{"x": 1, "y": 1}')], done=True)])
    agent, _ = make_agent(client, executor)
    assert agent.run("open it") == "Opened it."
    assert executor.calls[0][0] == "click"
    assert len(client.requests) == 1  # no second model turn just to say it is finished


def test_a_failed_action_is_checked_even_when_marked_done(executor):
    def boom(*a, **k):
        raise RuntimeError("no display")

    executor.click = boom
    client = FakeClient([reply("Opened it.", calls=[tool_call("a", "click", '{"x": 1, "y": 1}')], done=True),
                         reply("That click failed.")])
    agent, _ = make_agent(client, executor)
    assert agent.run("open it") == "That click failed."
    assert len(client.requests) == 2


def test_tool_exception_reported_to_model(executor):
    def boom(*a, **k):
        raise RuntimeError("no display")

    executor.click = boom
    client = FakeClient([reply(calls=[tool_call("x", "click", '{"x":1,"y":1}')]), reply("hmm")])
    agent, _ = make_agent(client, executor)
    agent.run("go")
    tool_msg = [m for m in client.requests[1]["messages"] if m.get("role") == "tool"][0]
    assert "RuntimeError: no display" in tool_msg["content"]


def test_old_screenshots_pruned(executor):
    script = [reply(calls=[tool_call(f"c{i}", "click", '{"x":1,"y":1}')]) for i in range(4)] + [reply("done")]
    client = FakeClient(script)
    agent, _ = make_agent(client, executor, keep_screenshots=2)
    agent.run("go")
    last = client.requests[-1]["messages"]
    with_images = [m for m in last if isinstance(m.get("content"), list) and any(p["type"] == "image_url" for p in m["content"])]
    assert len(with_images) == 2


def test_stop_answers_every_tool_call(executor):
    agent_box = {}

    def click(*a, **k):
        agent_box["agent"].stop()  # user hits stop during the first action

    executor.click = click
    calls = [tool_call("a", "click", '{"x":1,"y":1}'), tool_call("b", "click", '{"x":2,"y":2}')]
    client = FakeClient([reply(calls=calls), reply("next run")])
    agent, _ = make_agent(client, executor)
    agent_box["agent"] = agent
    assert agent.run("go") == "Stopped."
    replied = {m["tool_call_id"] for m in agent.messages if m.get("role") == "tool"}
    assert replied == {"a", "b"}
    # The conversation stays valid for the next request.
    assert agent.run("again", look=False) == "next run"


def test_the_window_an_open_launches_is_in_front_before_the_text_is_typed(executor, monkeypatch):
    """The failure Joe saw live: after open, the screenshot still showed the old window, so the
    model typed into the wrong place. The batch is one turn - open then type - so the launch has to
    be focused before the typing runs."""
    from jevdive import windows
    from jevdive.windows import Window

    order = []

    def open_target(target):
        order.append(("open", target))
        return "app"

    executor.open = open_target
    real_type = executor.type_text

    def type_text(text):
        order.append(("type", text[:20]))
        real_type(text)

    executor.type_text = type_text
    monkeypatch.setattr(windows, "snapshot", lambda: {1: Window(1, "Notepad++", 100, 1200, 800)})
    monkeypatch.setattr(windows, "foreground", lambda: 1)

    def wait_for_app(*a, **k):
        order.append(("activate", "notepad"))
        return Window(7, "Untitled - Notepad", 222, 100, 50, 0, 0, True)

    monkeypatch.setattr(windows, "wait_for_app", wait_for_app)
    prompt = "a toon shader anime style image prompt for a game asset, 16:9"
    client = FakeClient([
        reply(calls=[tool_call("a", "open", '{"target": "notepad"}'),
                     tool_call("b", "type_text", json.dumps({"text": prompt}))]),
        reply("Typed it into Notepad."),
    ])
    agent, _ = make_agent(client, executor)
    agent.toolbox.look = lambda: make_shot()  # the shot is 100x50 real pixels, the window fits in it
    assert agent.run("open notepad and type the prompt") == "Typed it into Notepad."
    assert [step[0] for step in order] == ["open", "activate", "type"]
    tool_msgs = [m["content"] for m in client.requests[1]["messages"] if m.get("role") == "tool"]
    assert tool_msgs[0] == 'Opened notepad: "Untitled - Notepad" is in front now. Type into it.'
    assert executor.calls[-1] == ("type", prompt)


def test_step_limit(executor):

    script = [reply(calls=[tool_call(f"c{i}", "wait", '{"seconds": 0}')]) for i in range(3)]
    agent, _ = make_agent(FakeClient(script), executor, max_steps=3)
    assert "step limit" in agent.run("loop forever")


STEP_RE = re.compile(
    r"step (\d+): model (\d+\.\d+) s, actions (\d+\.\d+) s, settle (\d+\.\d+) s, screenshot (\d+\.\d+) s"
)


def _timed_records(caplog):
    return [r for r in caplog.records if r.name == "jevdive.agent" and r.getMessage().startswith("step ")]


def test_each_model_step_logs_its_timing(executor, caplog):
    """Every model step logs model/actions/settle/screenshot times from the injected clock."""
    client = FakeClient([
        reply(calls=[tool_call("c1", "click", json.dumps({"x": 1, "y": 2}))]),
        reply("Done."),
    ])
    now = [0.0]
    def clock():
        now[0] += 1.0
        return now[0]
    agent, _ = make_agent(client, executor, clock=clock)
    with caplog.at_level(logging.INFO, logger="jevdive.agent"):
        assert agent.run("click it") == "Done."
    assert len(client.requests) == 2  # one acting step, one answer step
    records = _timed_records(caplog)
    assert [int(STEP_RE.match(r.getMessage()).group(1)) for r in records] == [1, 2]
    for record in records:
        m = STEP_RE.match(record.getMessage())
        assert m is not None, record.getMessage()
        model, actions, settle, screenshot = (float(g) for g in m.groups()[1:])
        assert model >= 0 and actions >= 0 and settle >= 0 and screenshot >= 0
    # the ticking clock makes the model wait measurable
    assert float(STEP_RE.match(records[0].getMessage()).group(2)) > 0


def test_timing_comes_from_the_injected_clock(executor, caplog):
    """With a frozen clock every step logs 0.00 s, proving the times are not real time."""
    client = FakeClient([
        reply(calls=[tool_call("c1", "click", json.dumps({"x": 1, "y": 2}))]),
        reply("Done."),
    ])
    agent, _ = make_agent(client, executor, clock=lambda: 0.0)
    with caplog.at_level(logging.INFO, logger="jevdive.agent"):
        agent.run("click it")
    msgs = [r.getMessage() for r in _timed_records(caplog)]
    assert msgs == [
        "step 1: model 0.00 s, actions 0.00 s, settle 0.00 s, screenshot 0.00 s",
        "step 2: model 0.00 s, actions 0.00 s, settle 0.00 s, screenshot 0.00 s",
    ]


def test_model_duration_excludes_action_time(executor, caplog):
    """The model duration must not include the time spent running tool calls."""
    now = [0.0]

    def clock():
        return now[0]

    class TimingClient:
        """Advances the clock while the model thinks, distinct from action time."""

        def __init__(self):
            self.requests = []
            self.calls_made = 0
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

        def _create(self, **kwargs):
            self.requests.append(kwargs)
            now[0] += 5.0  # the model spends 5 s thinking
            if self.calls_made == 0:
                self.calls_made += 1
                call = SimpleNamespace(
                    id="c1", type="function",
                    function=SimpleNamespace(name="click", arguments=json.dumps({"x": 1, "y": 2})),
                )
                msg = SimpleNamespace(content="clicking", tool_calls=[call], done=False)
            else:
                msg = SimpleNamespace(content="Done.", tool_calls=None, done=False)
            return SimpleNamespace(choices=[SimpleNamespace(message=msg)])

    def slow_click(*a, **k):
        now[0] += 2.0  # each action spends 2 s

    client = TimingClient()
    executor.click = slow_click
    agent, _ = make_agent(client, executor, clock=clock)
    with caplog.at_level(logging.INFO, logger="jevdive.agent"):
        agent.run("click it")
    msgs = [r.getMessage() for r in _timed_records(caplog)]
    step1 = STEP_RE.match(msgs[0])
    assert step1 is not None, msgs
    model, actions, settle, screenshot = (float(g) for g in step1.groups()[1:])
    assert model == 5.00, msgs
    assert actions == 2.00, msgs
    assert model != model + actions  # the durations do not overlap


def test_context_included(executor):
    client = FakeClient([reply("ok")])
    agent, _ = make_agent(client, executor)
    agent.run("summarise", {"window": "Report.docx - Word", "selection": "Q3 revenue rose"}, look=False)
    text = client.requests[0]["messages"][1]["content"][0]["text"]
    assert "Report.docx - Word" in text and "Q3 revenue rose" in text


def _texts(message):
    content = message.get("content") or ""
    if isinstance(content, str):
        return content
    return " ".join(p.get("text", "") for p in content if p.get("type") == "text")


def test_what_the_user_says_mid_task_reaches_the_next_turn(executor):
    client = FakeClient([reply(calls=[tool_call("a", "click", '{"x": 1, "y": 1}')]), reply("Made it red.")])
    agent, _ = make_agent(client, executor)
    real_click = executor.click

    def click_and_hear(*a):
        real_click(*a)
        agent.steer("actually make it red")

    executor.click = click_and_hear
    assert agent.run("make the title bigger") == "Made it red."
    heard = [m for m in client.requests[1]["messages"] if "actually make it red" in _texts(m)]
    assert len(heard) == 1 and heard[0]["role"] == "user"


def test_user_taking_over_pauses_the_batch_then_it_looks_again_and_goes_on(executor):
    now = [0.0]
    client = FakeClient(
        [
            reply(calls=[tool_call("a", "click", '{"x": 1, "y": 1}'), tool_call("b", "type_text", '{"text": "hi"}')]),
            reply("Done."),
        ]
    )
    shots = []

    def capture():
        shots.append(make_shot())
        return shots[-1]

    box = ToolBox(executor, capture=capture, sleep=lambda s: now.__setitem__(0, now[0] + s))
    agent = Agent(client, "test-model", box, clock=lambda: now[0])
    real_click = executor.click

    def click_then_user_grabs_mouse(*a):
        real_click(*a)
        agent.hold(1.5)

    executor.click = click_then_user_grabs_mouse
    assert agent.run("say hi") == "Done."
    assert [c[0] for c in executor.calls] == ["click"]  # the typing waited for the user
    assert now[0] >= 1.5  # and the agent waited until they were quiet
    second = client.requests[1]["messages"]
    skipped = [m for m in second if m.get("tool_call_id") == "b"]
    assert "took over" in skipped[0]["content"]
    assert "used the computer" in _texts(second[-1])
    assert any(p["type"] == "image_url" for p in second[-1]["content"])  # a fresh look after the pause


def test_stop_ends_a_pause(executor):
    client = FakeClient([reply(calls=[tool_call("a", "click", '{"x": 1, "y": 1}')])])
    box = ToolBox(executor, capture=make_shot, sleep=lambda s: agent.stop())
    agent = Agent(client, "test-model", box, clock=lambda: 0.0)
    executor.click = lambda *a: agent.hold(5)
    assert agent.run("click") == "Stopped."


def test_custom_instructions_join_the_system_prompt(executor):
    client = FakeClient([reply("Namaste.")])
    time = FakeTime()
    box = ToolBox(executor, capture=make_shot, sleep=time.sleep, clock=time.clock)
    agent = Agent(client, "test-model", box, instructions="Answer in Hindi.")
    agent.run("hi")
    assert "Answer in Hindi." in client.requests[0]["messages"][0]["content"]


def test_the_model_is_told_the_scale_it_should_use(executor):
    for relative, scale in ((False, "are pixels in"), (True, "from 0 to 1000")):
        client = FakeClient([reply("Hi.")])
        agent, _ = make_agent(client, executor)
        agent.toolbox.relative = relative
        agent.reset()
        agent.run("hello")
        assert scale in client.requests[0]["messages"][0]["content"]


def _chunk(content=None, index=None, id=None, name=None, arguments=None):
    calls = None
    if name is not None or arguments is not None:
        calls = [SimpleNamespace(index=index, id=id, function=SimpleNamespace(name=name, arguments=arguments))]
    return SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=content, tool_calls=calls))])


class StreamingClient:
    """Streams scripted replies chunk by chunk, noting what the executor had done before each chunk."""

    def __init__(self, executor, *replies):
        self.executor = executor
        self.replies = list(replies)
        self.done_before = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, stream=False, **_):
        assert stream
        chunks = self.replies.pop(0)

        def play():
            for chunk in chunks:
                self.done_before.append(len(self.executor.calls))
                yield chunk
        return play()


def test_each_streamed_call_runs_before_the_reply_has_finished(executor):
    first = [_chunk(index=0, id="a", name="click", arguments='{"x": 1,'), _chunk(index=0, arguments=' "y": 2}'),
             _chunk(index=1, id="b", name="type_text", arguments='{"text": "hi"}'), _chunk(content="")]
    client = StreamingClient(executor, first, [_chunk(content="Typed it.")])
    agent, _ = make_agent(client, executor)
    assert agent.run("type hi") == "Typed it."
    assert executor.calls == [("click", 2, 4, "left", 1), ("type", "hi")]
    assert client.done_before[3] == 1  # the click was done while the model was still writing
    calls = [m for m in agent.messages if m.get("tool_calls")][0]["tool_calls"]
    assert [(c["id"], c["function"]["arguments"]) for c in calls] == [("a", '{"x": 1, "y": 2}'), ("b", '{"text": "hi"}')]


def test_streamed_calls_without_an_index_are_kept_apart(executor):
    first = [_chunk(id="a", name="press_keys", arguments='{"keys": ["ctrl", "t"]}'),
             _chunk(id="b", name="type_text", arguments='{"text": "news"}')]
    agent, _ = make_agent(StreamingClient(executor, first, [_chunk(content="Done.")]), executor)
    agent.run("new tab, type news")
    assert executor.calls == [("press", ("ctrl", "t")), ("type", "news")]


def test_stopping_mid_stream_leaves_every_call_answered(executor):
    first = [_chunk(index=0, id="a", name="click", arguments='{"x": 1, "y": 1}'),
             _chunk(index=1, id="b", name="click", arguments='{"x": 2, "y": 2}'), _chunk(index=2, id="c", name="click",
                                                                                     arguments='{"x": 3, "y": 3}')]
    client = StreamingClient(executor, first)
    agent, _ = make_agent(client, executor)
    real_click = executor.click
    executor.click = lambda *a, **k: (real_click(*a, **k), agent.stop())
    assert agent.run("click three times") == "Stopped."
    assert len(executor.calls) == 1
    asked = {c["id"] for m in agent.messages for c in m.get("tool_calls") or []}
    answered = {m["tool_call_id"] for m in agent.messages if m.get("role") == "tool"}
    assert asked and asked == answered


def test_the_list_of_controls_goes_with_each_screenshot_and_leaves_with_it(executor):
    from jevdive.elements import Element

    class Reader:
        def read(self, screen):
            return [Element("button", "Send", True, (10, 10, 30, 30))]

    client = FakeClient([reply(calls=[tool_call(str(i), "scroll", '{"amount": -5}')]) for i in range(3)] + [reply("Done")])
    agent, _ = make_agent(client, executor)
    agent.toolbox.reader = Reader()
    agent.run("read it all")
    last = client.requests[-1]["messages"]
    lists = [p["text"] for m in last if isinstance(m.get("content"), list) for p in m["content"]
             if p.get("text", "").startswith("Controls on screen")]
    assert len(lists) == 2 and '#1 button "Send" @10,10' in lists[-1]  # only with the screenshots still kept


def test_pressing_a_send_button_waits_for_review_even_unflagged(executor):
    from jevdive.elements import Element

    class Reader:
        def read(self, screen):
            return [Element("button", "Send", True, (10, 10, 30, 30)), Element("tab", "Inbox", True, (40, 10, 60, 30))]

        def check(self, el):
            pass

        def press(self, el):
            executor.calls.append(("press", el.name))
            return "invoke"

    client = FakeClient([reply(calls=[tool_call("a", "press", '{"element": 2}'), tool_call("b", "press", '{"element": 1}')]),
                         reply("ok")])
    asked = []
    agent, _ = make_agent(client, executor, confirm=lambda d: asked.append(d) or False)
    agent.toolbox.reader = Reader()
    agent.run("open the inbox and send it")
    assert asked == ['press(element=1) on button "Send"']  # the tab needed no review
    assert executor.calls == [("press", "Inbox")]
