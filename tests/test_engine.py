import json
import queue
import time

import sys

import pytest

from conftest import FakeClient, FakeExecutor, build_gguf, make_shot, reply, tool_call
from jevdive import actions, composer
from jevdive.agent import Agent
from jevdive.config import Config
from jevdive.engine import CHATTER, QUIT, Engine, JsonOverlay
from jevdive.tools import ToolBox


class Shell:
    """Plays the desktop shell: sends JSON lines, collects the engine's events."""

    def __init__(self, replies=(), cfg=None, confirm_all=False):
        self.events = queue.Queue()
        self.seen = []  # every event the shell pulled, so a test can look at what arrived before the reply
        self.executor = FakeExecutor()
        self.client = FakeClient(replies)
        self.saved = []
        cfg = cfg or Config(provider="openai", model="m", api_key="sk-test", confirm_all_actions=confirm_all)

        def make_agent(engine):
            box = ToolBox(self.executor, capture=make_shot, overlay=JsonOverlay(engine.emit, engine.speak),
                          sleep=lambda s: None)
            return Agent(self.client, "m", box, settle_seconds=0, confirm=engine.ask,
                         confirm_all=engine.cfg.confirm_all_actions, on_event=engine.on_agent_event)

        self.engine = Engine(cfg, self.events.put, make_agent, save=self.saved.append)

    def send(self, **msg):
        self.engine.handle_line(json.dumps(msg))

    def next(self, type_, timeout=5):
        while True:
            try:
                event = self.events.get(timeout=timeout)
            except queue.Empty:
                raise AssertionError(f"engine sent no {type_!r} event") from None
            self.seen.append(event)
            if event["type"] == type_:
                return event

    def drain(self, timeout=0.5):
        """Pull whatever is still waiting in the queue into seen (an action's last events can arrive after its reply)."""
        while True:
            try:
                event = self.events.get(timeout=timeout)
            except queue.Empty:
                return self.seen
            self.seen.append(event)

    def reply_to(self, id_):
        event = self.next("reply")
        assert event["id"] == id_
        return event


def test_task_clicks_and_finishes_with_the_answer():
    shell = Shell([
        reply(calls=[tool_call("1", "click", json.dumps({"x": 10, "y": 20}))]),
        reply("Done, I clicked it."),
    ])
    shell.send(type="task.run", text="click the button")
    assert shell.next("working")["on"] is True
    assert shell.next("finished")["answer"] == "Done, I clicked it."
    assert shell.executor.calls[0][:3] == ("click", 20, 40)  # screenshot was half size


def test_overlay_drawing_reaches_the_shell_in_screen_pixels():
    shell = Shell([
        reply(calls=[tool_call("1", "point", json.dumps({"x": 5, "y": 5, "label": "Here"}))]),
        reply("See the arrow."),
    ])
    shell.send(type="task.run", text="where is it")
    event = shell.next("overlay")
    assert event == {"type": "overlay", "op": "point", "args": {"x": 10, "y": 10, "label": "Here"}}
    shell.next("finished")


def test_sensitive_action_waits_for_the_user_and_can_be_denied():
    shell = Shell([
        reply(calls=[tool_call("1", "type_text", json.dumps({"text": "hello"}))]),
        reply("Okay, I won't."),
    ], confirm_all=True)
    shell.send(type="task.run", text="type hello")
    assert "hello" in shell.next("confirm")["text"]
    shell.send(type="task.confirm", ok=False)
    shell.next("finished")
    assert shell.executor.calls == []


def test_allowed_action_runs():
    shell = Shell([
        reply(calls=[tool_call("1", "type_text", json.dumps({"text": "hello"}))]),
        reply("Typed."),
    ], confirm_all=True)
    shell.send(type="task.run", text="type hello")
    shell.next("confirm")
    shell.send(type="task.confirm", ok=True)
    shell.next("finished")
    assert shell.executor.calls == [("type", "hello")]


def test_requests_get_replies_and_failures_do_not_kill_the_engine():
    shell = Shell()
    shell.send(type="nope", id=1)
    assert shell.reply_to(1)["ok"] is False
    shell.engine.handle_line("{not json")
    assert "Bad message" in shell.next("error")["text"]
    shell.send(type="hello", id=2)
    assert shell.reply_to(2)["ok"] is True


def test_saving_settings_puts_the_key_in_the_keychain_not_the_config(no_keychain):
    shell = Shell(cfg=Config(provider="openai"))
    shell.send(type="settings.save", id=1, provider="gemini", model="", api_key="AIza-secret", mouse_speed="fast")
    result = shell.reply_to(1)
    assert result["ok"] is True and result["result"]["ready"] is True
    assert no_keychain == {"gemini": "AIza-secret"}
    saved = shell.saved[-1]
    assert saved.provider == "gemini" and saved.api_key is None
    assert saved.mouse_speed == 0.15  # unreadable value keeps the old one


def test_the_context_gate_threshold_is_saved_shown_and_checked():
    shell = Shell()
    shell.send(type="settings.save", id=1, provider="openai", gate_threshold=0.75)
    assert shell.reply_to(1)["ok"] is True
    assert shell.saved[-1].gate_threshold == 0.75
    shell.send(type="settings.get", id=2)
    result = shell.reply_to(2)
    assert result["result"]["config"]["gate_threshold"] == 0.75
    shell.send(type="settings.save", id=3, provider="openai", gate_threshold=2)
    assert shell.reply_to(3)["ok"] is False
    shell.send(type="settings.save", id=4, provider="openai", gate_threshold="loud")
    assert shell.reply_to(4)["ok"] is False
    assert shell.engine.cfg.gate_threshold == 0.75


def test_new_shortcut_is_saved_and_reregistered():
    shell = Shell()
    registered = []
    shell.engine.on_saved = lambda cfg: registered.append(cfg.hotkey)
    shell.send(type="settings.save", id=1, provider="openai", hotkey="<CTRL>+<shift>+o")
    assert shell.reply_to(1)["ok"] is True
    assert registered == ["<ctrl>+<shift>+o"]


@pytest.mark.parametrize("bad", [
    {"provider": "openai", "base_url": "file:///etc/passwd"},
    {"provider": "openai", "hotkey": "o"},
    {"provider": "openai", "hotkey": "<ctrl>+<alt>"},
    {"provider": "openai", "hotkey": "<ctrl>+<nope>"},
    {"provider": "gemini", "base_url": "ftp://example.com"},
    {"provider": ""},
    {"provider": None},
    {"provider": "stt"},  # the speech-to-text key's account
    {"provider": "Acme Corp"},
    {"provider": "acme/../other"},
    {"provider": "acme", "base_url": "http://localhost:9999/v1", "hotkey": "o"},  # a key is not kept for a refused save
])
def test_bad_settings_are_refused(bad, no_keychain):
    shell = Shell()
    before = vars(shell.engine.cfg).copy()
    shell.send(type="settings.save", id=1, api_key="sk-new", **bad)
    assert shell.reply_to(1)["ok"] is False
    assert shell.saved == []
    assert vars(shell.engine.cfg) == before
    assert no_keychain == {}


def test_fetching_models_sends_the_env_key_only_to_the_active_provider(monkeypatch, no_keychain):
    import jevdive.llm

    sent = []
    monkeypatch.setattr(jevdive.llm, "list_models", lambda base, key, *_: sent.append((base, key)) or ["m"])
    monkeypatch.setenv("JEVDIVE_API_KEY", "sk-env")
    shell = Shell(cfg=Config(provider="acme", base_url="http://localhost:9999/v1", model="m"))
    for n, msg in enumerate([
        {"provider": "acme"},  # its own endpoint: the env key is its key
        {"provider": "acme", "base_url": "https://elsewhere.example/v1"},  # typed in: no env key
        {"provider": "openai"},  # another provider: its preset endpoint and its own key only
    ], 1):
        shell.send(type="models.list", id=n, **msg)
        assert shell.reply_to(n)["ok"] is True
    assert sent == [("http://localhost:9999/v1", "sk-env"), ("https://elsewhere.example/v1", ""),
                    ("https://api.openai.com/v1", "")]


def test_jev_images_turns_the_llm_vision_loop_off():
    shell = Shell()
    shell.send(type="settings.save", id=1, provider="openai", decision_images=True, llm_vision=True)
    reply = shell.next("reply")
    assert reply["ok"] is True
    assert shell.engine.cfg.decision_images is True
    assert shell.engine.cfg.llm_vision is False  # Jev reads the screen: the LLM stays conversational
    state = shell.engine.llm_vision({})
    assert state["capable"] is False and "conversational only" in state["reason"]
    shell.send(type="settings.save", id=2, provider="openai", decision_images=False, llm_vision=True)
    assert shell.next("reply")["ok"] is True and shell.engine.llm_vision({})["capable"] is True


def test_magnitude_load_reports_a_chip_with_a_percentage(monkeypatch):
    from jevdive import magnitude

    shell = Shell()
    calls = []

    def load(model_id, progress=None, **_kwargs):
        calls.append(model_id)
        for stage, fraction in (("compiling", 0.25), ("loading_weights", 0.75)):
            if progress:
                progress({"stage": stage, "fraction": fraction})
        return {"id": "instance", "modelId": model_id, "lifecycle": {"_tag": "Ready"}}

    monkeypatch.setattr(magnitude, "load_model", load)
    shell.send(type="magnitude.load", id=1, model_id="hf:org/repo/model.gguf")
    assert shell.next("reply")["ok"] is True
    # next() discards non-reply events, so read the run from seen after draining the queue
    deadline = time.time() + 5
    while time.time() < deadline and not any(e.get("state") == "loaded" for e in shell.seen if e["type"] == "magnitude"):
        shell.drain(0.1)
    loading = [e for e in shell.seen if e["type"] == "magnitude" and e.get("state") == "loading"]
    assert [event["percent"] for event in loading][-2:] == [25, 75]
    assert loading[-1]["stage"] == "loading weights" and "75%" in loading[-1]["text"]
    assert [e for e in shell.seen if e.get("state") == "loaded"]
    assert calls == ["hf:org/repo/model.gguf"]


def test_settings_list_plans_first_and_flag_saved_keys(no_keychain):
    no_keychain["groq"] = "gsk"
    shell = Shell()
    shell.send(type="settings.get", id=1)
    providers = shell.reply_to(1)["result"]["providers"]
    assert [p["kind"] for p in providers[:3]] == ["plan", "plan", "plan"]
    by_id = {p["id"]: p for p in providers}
    assert by_id["groq"]["has_key"] is True and by_id["openai"]["has_key"] is False
    assert "installed" in by_id["chatgpt"]


def test_nvidia_is_offered_as_an_api_provider_with_a_vision_model():
    shell = Shell(cfg=Config(provider="nvidia"))
    shell.send(type="settings.get", id=1)
    by_id = {p["id"]: p for p in shell.reply_to(1)["result"]["providers"]}
    nvidia = by_id["nvidia"]
    assert nvidia["kind"] == "api"
    assert nvidia["default_model"] == "nvidia/nemotron-3.5-super-vl-120b-a12b"
    assert nvidia["base_url"] == "https://integrate.api.nvidia.com/v1"
    assert nvidia["custom"] is False
    assert "build.nvidia.com" in nvidia["help"]
    assert "free" in nvidia["hint"]


def test_nvidia_resolves_its_key_from_the_environment(monkeypatch):
    monkeypatch.setenv("NVIDIA_API_KEY", "nvapi-test")
    base, model, key = Config(provider="nvidia").resolve()
    assert base == "https://integrate.api.nvidia.com/v1"
    assert model == "nvidia/nemotron-3.5-super-vl-120b-a12b"
    assert key == "nvapi-test"


def test_free_tier_hints_are_listed_for_the_providers_that_have_one():
    shell = Shell()
    shell.send(type="settings.get", id=1)
    by_id = {p["id"]: p for p in shell.reply_to(1)["result"]["providers"]}
    assert "free" in by_id["gemini"]["hint"]
    assert by_id["openai"]["hint"] == ""  # no free tier: nothing to promise


def test_a_saved_custom_provider_is_marked_custom():
    shell = Shell(cfg=Config(provider="openai"))
    shell.send(type="settings.save", id=1, provider="on-prem", base_url="http://localhost:8080/v1",
               model="local-v1")
    shell.reply_to(1)
    shell.send(type="settings.get", id=2)
    by_id = {p["id"]: p for p in shell.reply_to(2)["result"]["providers"]}
    assert by_id["on-prem"]["custom"] is True
    assert by_id["openai"]["custom"] is False


def test_a_typed_endpoint_never_receives_another_providers_saved_key(monkeypatch, no_keychain):
    import jevdive.llm

    sent = []
    monkeypatch.setattr(jevdive.llm, "list_models", lambda base, key, *_: sent.append((base, key)) or ["m"])
    no_keychain["acme"] = "sk-saved"
    shell = Shell(cfg=Config(provider="acme", base_url="http://localhost:9999/v1", model="m"))
    shell.send(type="models.list", id=1, provider="acme", base_url="https://someone-else.example/v1")
    shell.reply_to(1)
    assert sent == [("https://someone-else.example/v1", "")]  # the saved key stays with its own endpoint


def test_a_custom_provider_can_be_saved_with_its_own_key_and_base_url(no_keychain):
    shell = Shell(cfg=Config(provider="openai"))
    shell.send(type="settings.save", id=1, provider="acme", base_url="http://localhost:9999/v1",
               model="acme-v1", api_key="sk-acme")
    result = shell.reply_to(1)
    assert result["ok"] is True
    assert no_keychain == {"acme": "sk-acme"}
    saved = shell.saved[-1]
    assert saved.provider == "acme" and saved.base_url == "http://localhost:9999/v1"
    assert saved.model == "acme-v1" and saved.api_key is None  # keys never land in config.json


def test_a_custom_provider_is_listed_in_settings_without_a_key():
    shell = Shell(cfg=Config(provider="openai"))
    shell.send(type="settings.save", id=1, provider="on-prem", base_url="http://localhost:8080/v1",
               model="local-v1")
    assert shell.reply_to(1)["ok"] is True
    shell.send(type="settings.get", id=2)
    by_id = {p["id"]: p for p in shell.reply_to(2)["result"]["providers"]}
    assert by_id["on-prem"]["kind"] == "api"
    assert by_id["on-prem"]["base_url"] == "http://localhost:8080/v1"
    assert by_id["on-prem"]["has_key"] is False


def test_no_model_configured_says_so_instead_of_running():
    shell = Shell(cfg=Config(provider="openai"))
    shell.send(type="task.run", text="anything")
    assert "Settings" in shell.next("status")["text"]
    assert shell.next("finished")["answer"] == ""
    assert shell.client.requests == []


def test_switching_provider_closes_the_old_client_and_warms_the_new_one(no_keychain):
    shell = Shell()
    warmed, closed = [], []
    shell.client.warm = lambda *ahead: warmed.append(True)
    shell.client.close = lambda: closed.append(True)
    shell.engine.prewarm()
    shell.send(type="settings.save", id=1, provider="gemini", api_key="AIza")
    assert shell.reply_to(1)["ok"] is True
    assert closed == [True]
    deadline = time.monotonic() + 2
    while not warmed and time.monotonic() < deadline:  # warm-up runs on its own thread
        time.sleep(0.01)
    assert warmed


def test_a_new_chat_warms_its_conversation():
    shell = Shell()
    shell.engine.prewarm()
    warmed = []
    shell.client.warm = lambda model, messages, tools: warmed.append(len(messages))
    shell.send(type="chat.new", id=1)
    shell.reply_to(1)
    deadline = time.monotonic() + 2
    while not warmed and time.monotonic() < deadline:  # warm-up runs on its own thread
        time.sleep(0.01)
    assert warmed == [1]  # only the system prompt: the conversation is fresh

@pytest.mark.skipif(sys.platform != "win32", reason="app names come from the Windows Start menu")
def test_simple_commands_are_answered_without_the_model():
    shell = Shell()
    shell.engine.quick = lambda text: "Opened chrome." if text == "open chrome" else None
    shell.send(type="task.run", text="open chrome")
    assert shell.next("finished")["answer"] == "Opened chrome."
    assert shell.client.requests == []


class FakeRecorder:
    """Each take() hands over the next sentence; on_done() plays the speaker going quiet."""

    def __init__(self):
        self.on_done = self.on_pause = None
        self.open = False
        self.version = 0
        self.heard_at = 0.0  # when sound last came in
        self.starts = self.refreshed = 0
        self.broken = False  # no microphone to open
        self.microphone = ""

    def microphones(self):
        return ["USB headset", "Laptop microphone"]

    def start(self, on_level, on_done, continuous=False, on_pause=None):
        self.starts += 1
        if self.broken:
            raise OSError("no input device")
        on_level(0.05)
        self.on_done, self.on_pause = on_done, on_pause
        self.open = True

    def refresh(self):
        self.refreshed += 1

    def take(self):
        return b"wav"

    def stop(self):
        self.open = False
        return b"wav"


def with_voice(shell, *said):
    sentences = list(said)
    shell.engine.recorder = FakeRecorder()
    shell.engine.transcribe = lambda wav: sentences.pop(0) if sentences else ""
    return shell.engine.recorder


def test_speaking_runs_the_task_when_the_speaker_goes_quiet():
    shell = Shell([reply("Hello there.")])
    recorder = with_voice(shell, "say hello")
    shell.send(type="voice.start")
    assert shell.next("recording")["on"] is True
    assert shell.next("level")["value"] == 0.05
    recorder.on_done()  # silence detected
    assert shell.next("transcript")["text"] == "say hello"
    assert shell.next("finished")["answer"] == "Hello there."
    assert "say hello" in json.dumps(shell.client.requests[0]["messages"])


def test_cancelled_recording_runs_nothing():
    shell = Shell()
    with_voice(shell, "delete everything")
    shell.send(type="voice.start")
    shell.send(type="voice.stop", cancel=True)
    assert shell.next("recording")["on"] is True
    assert shell.next("recording")["on"] is False
    with pytest.raises(AssertionError):
        shell.next("transcript", timeout=0.3)
    assert shell.client.requests == []


def test_silence_is_not_a_task():
    shell = Shell()
    with_voice(shell, "")
    shell.send(type="voice.start")
    shell.send(type="voice.stop")
    assert "catch" in shell.next("status")["text"]
    assert shell.client.requests == []


def test_talking_or_typing_during_a_task_steers_it_instead_of_starting_another():
    shell = Shell([
        reply(calls=[tool_call("1", "type_text", json.dumps({"text": "hello"}))]),
        reply("Made it red."),
    ], confirm_all=True)
    shell.send(type="task.run", text="make the title bigger")
    shell.next("confirm")  # the task is mid-way
    shell.send(type="task.run", text="actually make it red")
    shell.send(type="task.confirm", ok=True)
    assert shell.next("finished")["answer"] == "Made it red."
    assert len(shell.client.requests) == 2
    assert "actually make it red" in json.dumps(shell.client.requests[1]["messages"])


def test_custom_instructions_are_saved_and_checked():
    shell = Shell()
    shell.send(type="settings.save", id=1, provider="openai", instructions="  Answer in Hindi.  ")
    assert shell.reply_to(1)["ok"] is True
    assert shell.saved[-1].instructions == "Answer in Hindi."
    shell.send(type="settings.get", id=2)
    assert shell.reply_to(2)["result"]["config"]["instructions"] == "Answer in Hindi."
    shell.send(type="settings.save", id=3, provider="openai", instructions="x" * 5000)
    assert shell.reply_to(3)["ok"] is False


def test_it_keeps_listening_so_a_second_sentence_changes_the_running_task():
    shell = Shell([
        reply(calls=[tool_call("1", "type_text", json.dumps({"text": "Dear Sam"}))]),
        reply("Wrote it to Alex."),
    ], confirm_all=True)
    recorder = with_voice(shell, "write an email to Sam", "and send it to Alex")
    shell.send(type="voice.start")
    recorder.on_done()  # first sentence: the task starts
    assert shell.next("transcript")["text"] == "write an email to Sam"
    shell.next("confirm")  # mid-task, still listening
    assert recorder.open
    recorder.on_done()  # second sentence
    time.sleep(0.2)  # a review is open, but this is not a yes or a no: it waits for the next turn
    shell.send(type="task.confirm", ok=True)
    assert shell.next("finished")["answer"] == "Wrote it to Alex."
    assert "and send it to Alex" in json.dumps(shell.client.requests[1]["messages"])




def always_on(replies=(), wake_word=True, confirm_all=False):
    cfg = Config(provider="openai", model="m", api_key="sk-test", wake_word=wake_word,
                 confirm_all_actions=confirm_all)
    return Shell(replies, cfg=cfg)


def test_always_on_acts_only_on_sentences_that_start_with_the_wake_word():
    shell = always_on([reply("Opened it.")])
    recorder = with_voice(shell, "turn that music down", "Jev, open the downloads folder")
    shell.engine.listen()
    recorder.on_done()  # someone in the room, not talking to JevDive
    recorder.on_done()
    assert shell.next("transcript")["text"] == "open the downloads folder"
    assert shell.next("finished")["answer"] == "Opened it."
    assert len(shell.client.requests) == 1
    assert "turn that music down" not in json.dumps(shell.client.requests[0]["messages"])


def test_saying_only_the_wake_word_takes_the_next_sentence(monkeypatch):
    monkeypatch.setattr(composer, "compose", lambda *a, **k: {"text": "Go ahead.", "provider": "openai"})
    shell = always_on([reply("Done.")])
    recorder = with_voice(shell, "Hey Jev.", "what time is it")
    shell.engine.listen()
    recorder.on_done()
    recorder.on_done()
    assert shell.next("transcript")["text"] == "what time is it"
    shell.next("finished")


def chained(text="I'm here. What do you need?"):
    """A stand-in for the LLM chain: records every composer call, then answers with one line."""
    calls = []

    def compose(cfg, instruction, *, context="", max_tokens=0, **kwargs):
        calls.append({"instruction": instruction, "context": context, "max_tokens": max_tokens})
        return {"text": text, "provider": "openai", "model": "m", "ms": 1}

    return compose, calls


def test_only_the_wake_word_gets_a_spoken_reply(monkeypatch):
    compose, calls = chained()
    monkeypatch.setattr(composer, "compose", compose)
    shell, speaker = talking(wake_word=True)
    recorder = with_voice(shell, "Hey Jev.")
    shell.engine.listen()
    recorder.on_done()
    assert shell.next("summon")["label"] == ""
    reply = shell.next("jev_reply")
    assert reply["ok"] is True and reply["text"] == "I'm here. What do you need?"
    # shown on screen the way every other spoken line is, then said
    assert shell.next("overlay") == {"type": "overlay", "op": "say", "args": {"text": reply["text"]}}
    end = time.monotonic() + 5
    while speaker.said[-1:] != [reply["text"]] and time.monotonic() < end:
        time.sleep(0.005)
    assert speaker.said == [reply["text"]]
    assert calls and "wake word" in calls[0]["instruction"]
    assert calls[0]["max_tokens"] > 0 and isinstance(calls[0]["context"], str)
    assert shell.client.requests == []  # being addressed is not a task


def test_a_greeting_after_the_wake_word_goes_to_the_llm(monkeypatch):
    compose, calls = chained("I'm good, thanks - what do you need?")
    monkeypatch.setattr(composer, "compose", compose)
    shell = always_on()
    recorder = with_voice(shell, "Hey Jev, how are you?")
    shell.engine.listen()
    recorder.on_done()
    reply = shell.next("jev_reply")
    assert reply["ok"] is True and reply["text"] == "I'm good, thanks - what do you need?"
    assert "how are you" in calls[0]["instruction"]
    assert shell.client.requests == []  # a greeting is chatter, not a task


def test_a_command_after_the_wake_word_never_asks_the_llm_chat(monkeypatch):
    def compose(cfg, instruction, **kwargs):
        raise AssertionError("a task must never go to the LLM chat")

    monkeypatch.setattr(composer, "compose", compose)
    shell = always_on([reply("Opened it.")])
    recorder = with_voice(shell, "Jev, open notepad")
    shell.engine.listen()
    recorder.on_done()
    assert shell.next("finished")["answer"] == "Opened it."
    assert "open notepad" in json.dumps(shell.client.requests[0]["messages"])
    assert [event for event in shell.drain() if event["type"] == "jev_reply"] == []


def test_a_reply_that_fails_is_a_friendly_line_not_an_error(monkeypatch):
    def compose(cfg, instruction, **kwargs):
        raise RuntimeError("provider down")

    monkeypatch.setattr(composer, "compose", compose)
    shell = always_on()
    recorder = with_voice(shell, "Jev")
    shell.engine.listen()
    recorder.on_done()
    reply = shell.next("jev_reply")
    assert reply["ok"] is False and reply["text"] == "I'm here, but I couldn't reach the model just now."


def test_the_stt_sidecar_final_for_the_wake_word_answers_too(monkeypatch):
    compose, calls = chained()
    monkeypatch.setattr(composer, "compose", compose)
    shell = always_on()
    shell.engine._stt_event({"type": "final", "text": "Hey Jev", "model": "x", "t": 1.0})
    reply = shell.next("jev_reply")
    assert reply["ok"] is True and calls


def test_a_spoken_open_launches_the_app_without_the_decision_model(monkeypatch):
    opened = []
    monkeypatch.setattr("jevdive.apps.quick_open", lambda text: ("Notepad", "notepad.exe"))
    monkeypatch.setattr(actions.Executor, "open", lambda self, program: opened.append(program))
    shell = always_on()
    shell.engine._stt_event({"type": "final", "text": "Jev, open notepad", "model": "x", "t": 1.0})
    assert shell.next("finished")["answer"] == "Opened Notepad."
    assert opened == ["notepad.exe"]


@pytest.mark.parametrize("said", ["how are you", "how are you doing", "hi there", "thanks mate", "okay", "are you there", "who are you", "good morning"])
def test_plain_chatter_is_a_conversational_turn(said):
    assert CHATTER.match(said)


@pytest.mark.parametrize("said", ["open notepad", "type hi and bye", "what time is it", "write to Sam", "close the window", "thanks for nothing"])
def test_a_task_is_never_chatter(said):
    assert CHATTER.match(said) is None


def test_an_unfinished_partial_is_never_answered(monkeypatch):
    compose, calls = chained()
    monkeypatch.setattr(composer, "compose", compose)
    shell = always_on()
    shell.engine._stt_event({"type": "partial", "text": "Jev", "model": "x", "t": 0.5})
    with pytest.raises(AssertionError):  # the wake word on a partial only readies the bar
        shell.next("jev_reply", timeout=0.3)
    assert calls == []


def test_without_the_wake_word_setting_every_sentence_is_a_task():
    shell = always_on([reply("Done.")], wake_word=False)
    recorder = with_voice(shell, "open notepad please")
    shell.engine.listen()
    recorder.on_done()
    assert shell.next("transcript")["text"] == "open notepad please"
    shell.next("finished")


def heard_from(shell):
    heard = []
    transcribe = shell.engine.transcribe
    shell.engine.transcribe = lambda wav: heard.append(wav) or transcribe(wav)
    return heard


def test_the_sentence_is_transcribed_while_the_speaker_pauses():
    shell = always_on([reply("Done.")], wake_word=False)
    recorder = with_voice(shell, "open notepad please")
    heard = heard_from(shell)
    shell.engine.listen()
    recorder.on_pause(b"so far", recorder.version)
    recorder.on_done()  # the pause turned out to be the end
    assert shell.next("transcript")["text"] == "open notepad please"
    assert heard == [b"so far"]  # transcribed once, before the sentence ended


def test_speaking_again_after_a_pause_transcribes_the_whole_sentence():
    shell = always_on([reply("Done.")], wake_word=False)
    recorder = with_voice(shell, "open", "open notepad please")
    heard = heard_from(shell)
    shell.engine.listen()
    recorder.on_pause(b"open", recorder.version)
    recorder.version += 1  # the speaker went on
    recorder.on_done()
    assert shell.next("transcript")["text"] == "open notepad please"
    assert heard == [b"open", b"wav"]


@pytest.mark.parametrize("said", ["Quit JevDive.", "close JevDive", "Jev, quit.", "Hey Jev, shut down"])
def test_saying_quit_jevdive_closes_the_app(said):
    shell = always_on()
    recorder = with_voice(shell, said)
    shell.engine.listen()
    recorder.on_done()
    shell.next("quit")
    assert not recorder.open


@pytest.mark.parametrize("said", ["quit", "close the window", "Jev, close the tab"])
def test_other_closing_words_are_not_a_quit(said):
    assert not QUIT.match(said)


def test_a_microphone_that_stops_sending_sound_is_opened_again():
    shell = always_on()
    recorder = with_voice(shell)
    shell.engine.listen()
    recorder.heard_at = 100.0
    shell.engine.check_microphone(now=101.0)  # sound came in a moment ago
    assert recorder.starts == 1
    shell.engine.check_microphone(now=110.0)  # unplugged, or the PC slept
    assert recorder.starts == 2 and recorder.open and recorder.refreshed == 1


def test_a_microphone_that_failed_to_open_is_tried_again_and_reported_once():
    shell = always_on()
    recorder = with_voice(shell)
    recorder.broken = True
    shell.engine.listen()
    shell.engine.check_microphone(now=10.0)
    recorder.broken = False  # plugged back in
    shell.engine.check_microphone(now=20.0)
    assert recorder.open
    shell.next("error")
    errors = [e for e in iter(lambda: shell.events.get_nowait() if not shell.events.empty() else None, None)
              if e["type"] == "error"]
    assert errors == []  # one error for the whole outage, not one every check


def test_a_muted_microphone_stays_muted():
    shell = always_on()
    recorder = with_voice(shell)
    shell.engine.listen()
    shell.send(type="voice.stop", cancel=True)
    shell.next("recording")
    shell.engine.check_microphone(now=1000.0)
    assert recorder.starts == 1 and not recorder.open


def test_silence_never_ends_always_on_listening():
    shell = always_on()
    recorder = with_voice(shell)
    shell.engine.listen()
    recorder.on_done()
    recorder.on_done()
    time.sleep(0.2)
    assert recorder.open


def test_yes_and_no_answer_a_review_by_voice():
    shell = always_on([
        reply(calls=[tool_call("1", "type_text", json.dumps({"text": "hi"}))]),
        reply(calls=[tool_call("2", "type_text", json.dumps({"text": "bye"}))]),
        reply("One typed, one not."),
    ], confirm_all=True)
    recorder = with_voice(shell, "Jev, type hi and bye", "yes please", "no")
    shell.engine.listen()
    recorder.on_done()
    shell.next("confirm")
    recorder.on_done()  # "yes please"
    shell.next("confirm")
    recorder.on_done()  # "no"
    shell.next("finished")
    assert [c[0] for c in shell.executor.calls] == ["type"]


def test_stopping_a_task_keeps_always_on_listening():
    shell = always_on([reply(calls=[tool_call("1", "type_text", json.dumps({"text": "x"}))])], confirm_all=True)
    recorder = with_voice(shell, "Jev, type x")
    shell.engine.listen()
    recorder.on_done()
    shell.next("confirm")
    shell.send(type="task.stop")
    shell.next("finished")
    assert recorder.open


def test_no_with_a_correction_denies_and_passes_the_correction_on():
    shell = always_on([
        reply(calls=[tool_call("1", "type_text", json.dumps({"text": "Dear Sam"}))]),
        reply("Wrote to Alex instead."),
    ], confirm_all=True)
    recorder = with_voice(shell, "Jev, write to Sam", "no, write to Alex")
    shell.engine.listen()
    recorder.on_done()
    shell.next("confirm")
    recorder.on_done()
    assert shell.next("finished")["answer"] == "Wrote to Alex instead."
    assert shell.executor.calls == []
    assert "write to Alex" in json.dumps(shell.client.requests[1]["messages"])


def test_the_log_says_what_happened_but_not_what_was_said(caplog, monkeypatch):
    monkeypatch.delenv("JEVDIVE_LOG_WORDS", raising=False)
    caplog.set_level("DEBUG")
    shell = Shell([reply("Your card ends in 4111.")])
    recorder = with_voice(shell, "my card number is 4111")
    shell.send(type="voice.start")
    recorder.on_done()
    shell.next("finished")
    _logged(caplog, "answer after")
    assert "4111" not in caplog.text
    assert "heard: (22 characters)" in caplog.text and "task: (22 characters)" in caplog.text


def test_words_are_logged_when_asked_for(caplog, monkeypatch):
    monkeypatch.setenv("JEVDIVE_LOG_WORDS", "1")
    caplog.set_level("INFO")
    shell = Shell([reply("Three.")])
    shell.send(type="task.run", text="what time is it")
    shell.next("finished")
    _logged(caplog, "answer after")
    assert "task: what time is it" in caplog.text and ": Three." in caplog.text


def _logged(caplog, text):
    end = time.monotonic() + 5
    while text not in caplog.text:
        assert time.monotonic() < end, f"never logged {text!r}"
        time.sleep(0.005)


def test_microphone_choice_is_saved_listed_and_reopens_the_mic():
    shell = Shell()
    recorder = with_voice(shell, "say hello")
    shell.send(type="voice.start")
    assert shell.next("recording")["on"] is True
    shell.next("level")
    starts = recorder.starts
    shell.send(type="settings.save", id=1, provider="openai", microphone="  USB headset  ")
    assert shell.reply_to(1)["ok"] is True
    assert shell.saved[-1].microphone == "USB headset"
    assert recorder.starts == starts + 1  # reopened at once, no restart
    assert recorder.microphone == "USB headset"
    shell.send(type="settings.get", id=2)
    assert shell.reply_to(2)["result"]["config"]["microphone"] == "USB headset"
    shell.send(type="microphones.list", id=3)
    assert shell.reply_to(3)["result"] == ["USB headset", "Laptop microphone"]
    # Saving again without a microphone field keeps the choice (older shells).
    shell.send(type="settings.save", id=4, provider="openai")
    assert shell.reply_to(4)["ok"] is True
    assert shell.saved[-1].microphone == "USB headset"


def test_changing_the_microphone_drops_a_pause_transcript_from_the_old_one():
    shell = Shell()
    recorder = with_voice(shell, "the old sentence")
    shell.send(type="voice.start")
    assert shell.next("recording")["on"] is True
    shell.next("level")
    recorder.on_pause(b"wav", recorder.version)  # speaker paused; early transcript ready
    assert shell.engine.early is not None
    shell.send(type="settings.save", id=1, provider="openai", microphone="USB headset")
    assert shell.reply_to(1)["ok"] is True
    # The restart must not let the next sentence submit the old transcript.
    assert shell.engine.early is None


def test_overlapping_listen_calls_open_the_microphone_once():
    import threading

    shell = Shell()
    recorder = with_voice(shell, "say hello")
    threads = [threading.Thread(target=shell.engine.listen) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert recorder.starts == 1


def _until(condition, timeout=5):
    end = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.005)


class FakeSpeaker:
    def __init__(self):
        self.said, self.hushed, self.speaking, self.voice = [], 0, False, "af_heart"

    def preview(self, voice, on_state):
        for state in ("loading", "speaking", "done"):
            on_state(state)

    def say(self, text):
        self.said.append(text)

    def hush(self):
        self.hushed += 1


def talking(replies=(), **cfg):
    cfg.setdefault("speak_captions", True)  # off by default; these tests are about a speaker that is on
    shell = Shell(replies, cfg=Config(provider="openai", model="m", api_key="sk-test", **cfg))
    shell.engine.speaker = FakeSpeaker()
    return shell, shell.engine.speaker


def captioned(answer="Done."):
    """The model shows a caption, then says something along with its next action, then answers."""
    return [reply(calls=[tool_call("1", "say", json.dumps({"text": "Opening your mail."}))]),
            reply("Now the newest one.", calls=[tool_call("2", "press_keys", json.dumps({"keys": ["enter"]}))]),
            reply(answer)]


def test_captions_are_spoken_and_a_bare_done_after_them_is_not():
    shell, speaker = talking(captioned("Done."))
    shell.send(type="task.run", text="open my newest mail")
    assert shell.next("finished")["answer"] == "Done."
    time.sleep(0.05)
    assert speaker.said == ["Opening your mail.", "Now the newest one."]


def test_an_answer_is_shown_at_the_bottom_and_spoken():
    shell, speaker = talking([reply("I've opened Excel for you."), reply("It is empty.")])
    for task, answer in (("open excel", "I've opened Excel for you."), ("what is in it", "It is empty.")):
        shell.send(type="task.run", text=task)
        shell.next("finished")
        assert shell.next("overlay") == {"type": "overlay", "op": "say", "args": {"text": answer}}
        end = time.monotonic() + 5  # it is said right after it is shown
        while speaker.said[-1:] != [answer] and time.monotonic() < end:
            time.sleep(0.005)
        assert speaker.said[-1] == answer


def test_errors_and_a_stopped_task_are_not_spoken():
    shell, speaker = talking([])  # no reply left: the client raises
    shell.send(type="task.run", text="hello")
    assert "went wrong" in shell.next("finished")["answer"]
    shell, stopped = talking([reply(calls=[tool_call("1", "type_text", json.dumps({"text": "hi"}))])],
                             confirm_all_actions=True)
    shell.send(type="task.run", text="type hi")
    shell.next("confirm")
    shell.send(type="task.stop")
    shell.next("finished")
    time.sleep(0.05)
    assert speaker.said == stopped.said == []


def test_captions_stay_silent_when_turned_off():
    shell, speaker = talking(captioned(), speak_captions=False)
    shell.send(type="task.run", text="open my newest mail")
    shell.next("finished")
    assert speaker.said == []


def test_stopping_the_task_stops_the_voice():
    shell, speaker = talking([reply(calls=[tool_call("1", "type_text", json.dumps({"text": "hi"}))])],
                             confirm_all_actions=True)
    shell.send(type="task.run", text="type hi")
    shell.next("confirm")
    before = speaker.hushed
    shell.send(type="task.stop")
    assert speaker.hushed == before + 1


def test_a_caption_that_races_a_stop_is_not_spoken():
    # The task is marked stopped before the voice is hushed, so a caption that arrives in between is refused.
    shell, speaker = talking([reply(calls=[tool_call("1", "type_text", json.dumps({"text": "hi"}))])],
                             confirm_all_actions=True)
    shell.send(type="task.run", text="type hi")
    shell.next("confirm")
    hush = speaker.hush

    def caption_arrives_then_hush():
        shell.engine.speak("Typing hi.")
        hush()

    speaker.hush = caption_arrives_then_hush
    shell.send(type="task.stop")
    shell.next("status")
    assert "Typing hi." not in speaker.said


def test_talking_to_jevdive_hushes_it():
    shell, speaker = talking([reply("Hi.")])
    shell.send(type="voice.start")
    assert speaker.hushed == 1
    shell.send(type="task.run", text="hello")
    assert speaker.hushed == 2


def test_muting_the_microphone_or_turning_captions_off_hushes_it_too():
    shell, speaker = talking()
    shell.send(type="voice.stop", cancel=True)
    assert speaker.hushed == 1
    shell.send(type="settings.save", provider="openai", speak_captions=False)
    assert speaker.hushed == 2
    shell.send(type="voice.hush")  # the settings window closed during a preview
    assert speaker.hushed == 3


def test_a_caption_that_comes_after_stop_is_not_spoken():
    shell, speaker = talking([reply("Hi.")])
    shell.send(type="task.run", text="hello")
    shell.next("finished")
    _until(lambda: speaker.said == ["Hi."])
    shell.engine.agent.stop()
    shell.engine.on_agent_event("assistant", "One more thing.")
    assert speaker.said == ["Hi."]


def test_a_voice_can_be_heard_and_chosen_in_settings():
    shell, speaker = talking()
    shell.send(type="settings.get", id=1)
    assert "am_adam" in shell.reply_to(1)["result"]["voices"]
    shell.send(type="voice.preview", voice="am_adam")
    assert shell.next("preview") == {"type": "preview", "voice": "am_adam", "state": "loading"}
    assert speaker.voice == "af_heart"  # heard, not chosen yet
    shell.send(type="settings.save", id=2, provider="openai", speaker_voice="am_adam")
    assert shell.reply_to(2)["ok"] is True
    assert speaker.voice == "am_adam" and shell.saved[-1].speaker_voice == "am_adam"


def test_an_unknown_voice_is_refused():
    shell, speaker = talking()
    shell.send(type="settings.save", id=1, provider="openai", speaker_voice="../secrets")
    assert shell.reply_to(1)["ok"] is False and speaker.voice == "af_heart"
    shell.send(type="voice.preview", id=2, voice="hf://someone/else.wav")
    assert shell.reply_to(2)["ok"] is False


def test_speaking_can_be_turned_off_in_settings():
    shell, _ = talking()
    shell.send(type="settings.save", id=1, provider="openai", speak_captions=False)
    assert shell.reply_to(1)["ok"] is True
    shell.send(type="settings.get", id=2)
    result = shell.reply_to(2)["result"]
    assert result["config"]["speak_captions"] is False and result["can_speak"] is True


def test_default_keybinds_and_theme():
    cfg = Config()
    assert cfg.hotkey == "<ctrl>+<shift>+<space>"  # the call toggle
    assert cfg.stop_key == "esc"
    assert cfg.theme == "paper"


def test_keybinds_and_theme_are_saved_and_announced():
    shell = Shell()
    shell.send(type="settings.save", id=1, provider="openai", stop_key="F12", theme="Night")
    assert shell.next("theme")["theme"] == "night"  # every window re-themes before the reply lands
    assert shell.reply_to(1)["ok"] is True
    saved = shell.saved[-1]
    assert saved.stop_key == "f12" and saved.theme == "night"
    shell.send(type="settings.get", id=2)
    config = shell.reply_to(2)["result"]["config"]
    assert config["stop_key"] == "f12" and config["theme"] == "night"
    shell.send(type="hello", id=3)
    hello = shell.reply_to(3)["result"]
    assert hello["theme"] == "night" and hello["stop_key"] == "f12"


@pytest.mark.parametrize("bad", [
    {"stop_key": "ctrl+o"},
    {"stop_key": "esc esc"},
    {"stop_key": ""},
    {"theme": "blue"},
    {"theme": ""},
])
def test_bad_stop_key_or_theme_is_refused(bad):
    shell = Shell()
    before = vars(shell.engine.cfg).copy()
    shell.send(type="settings.save", id=1, provider="openai", **bad)
    assert shell.reply_to(1)["ok"] is False
    assert shell.saved == []
    assert vars(shell.engine.cfg) == before


def test_keybinds_and_theme_survive_a_restart(tmp_path):
    from jevdive.config import load_config, save_config

    path = tmp_path / "config.json"
    shell = Shell()
    shell.engine.save = lambda cfg: save_config(cfg, path)
    shell.send(type="settings.save", id=1, provider="openai", hotkey="<ctrl>+<alt>+o", stop_key="F12", theme="night")
    shell.next("theme")
    assert shell.reply_to(1)["ok"] is True
    reloaded = load_config(path)  # what the next engine start reads
    assert (reloaded.hotkey, reloaded.stop_key, reloaded.theme) == ("<ctrl>+<alt>+o", "f12", "night")


def test_decision_run_validates_goal_and_provider():
    shell = Shell()
    shell.send(type="decision.run", id=1)
    assert "goal is required" in shell.reply_to(1)["error"]
    shell.send(type="decision.run", id=2, goal="press Seven", pid=10, window_id=20)
    reply = shell.reply_to(2)
    assert reply["ok"] is True and reply["result"]["pid"] == 10  # the mock provider needs no model


def test_decision_run_refuses_an_unknown_provider():
    shell = Shell(cfg=Config(provider="openai", model="m", decision_provider="telepathy"))
    shell.send(type="decision.run", id=1, goal="press Seven", pid=10, window_id=20)
    assert "unknown decision provider" in shell.reply_to(1)["error"]


def test_stop_ends_a_running_decision_task():
    shell = Shell()
    shell.engine.decision_running = True
    shell.send(type="task.stop")
    assert shell.engine.decision_stop.is_set()


def test_the_kev_server_state_records_its_port_in_the_config():
    shell = Shell()
    shell.engine._on_kev_state({"state": "starting", "model": "kev-4b", "port": 8010, "restarts": 0, "error": ""})
    assert shell.engine.cfg.kev_port == 0 and shell.saved == []  # nothing answers yet
    shell.engine._on_kev_state({"state": "running", "model": "kev-4b", "port": 8010, "restarts": 0, "error": ""})
    assert shell.engine.cfg.kev_port == 8010 and len(shell.saved) == 1
    shell.engine._on_kev_state({"state": "running", "model": "kev-4b", "port": 8010, "restarts": 1, "error": ""})
    assert len(shell.saved) == 1  # the same port is not saved again
    shell.engine._on_kev_state({"state": "stopped", "model": "", "port": 0, "restarts": 0, "error": ""})
    assert shell.engine.cfg.kev_port == 0 and len(shell.saved) == 2
    assert shell.next("kev")["state"] == "starting"


def test_the_watchdog_ticks_only_while_a_local_server_should_be_running():
    shell = Shell()
    ticks = []

    class Sup:
        def __init__(self, state, process):
            self.current = type("S", (), {"state": state, "process": process})()

        def check(self):
            ticks.append(self.current.state)
            return {}

    shell.engine._kev = Sup("running", object())
    shell.engine._kev_tick()
    shell.engine._kev = Sup("stopped", None)
    shell.engine._kev_tick()
    shell.engine._kev = Sup("starting", object())
    shell.engine._kev_tick()
    assert ticks == ["running"]


def test_a_killed_local_server_is_restarted_once_then_reported_unhealthy(monkeypatch, tmp_path):
    from jevdive import kev_servers

    popped = []

    class FakeProc:
        def __init__(self):
            self.returncode = None
            self.alive = True

        def poll(self):
            return None if self.alive else self.returncode

        def terminate(self):
            self.alive = False

        def kill(self):
            self.alive = False

        def wait(self, timeout=None):
            return 0

    def popen(argv, **kwargs):
        proc = FakeProc()
        proc.argv = argv
        popped.append(proc)
        return proc

    spec = kev_servers.LocalDecisionModel(id="m", label="M", kind="llama", filename="m.gguf", port=8010)
    (tmp_path / "m.gguf").write_bytes(build_gguf())
    sup = kev_servers.KevSupervisor(models=[spec], models_dir=tmp_path, health=lambda port: len(popped) - 1 >= 0 and popped[-1].alive, popen=popen, sleep=lambda s: None, clock=lambda: 0.0, vram_free_mb=lambda: 0, start_timeout=1.0)
    sup.argv = lambda spec, path: ["llama-server"]
    sup.select(spec.id)
    assert sup.status()["state"] == "running"

    popped[-1].alive = False
    popped[-1].returncode = 3
    restarted = sup.check()
    assert restarted["state"] == "running" and restarted["restarts"] == 1 and len(popped) == 2

    popped[-1].alive = False
    popped[-1].returncode = 3
    dead = sup.check()
    assert dead["state"] == "unhealthy" and "again" in dead["error"] and len(popped) == 2

def test_llm_vision_is_a_setting_the_user_can_tick(tmp_path):
    shell = Shell(cfg=Config(provider="magnitude", model="hf:qvac", base_url="http://127.0.0.1:10100/inference/v1"))
    from jevdive.llm import vision_state

    capable, reason = vision_state(shell.engine.cfg, provider="magnitude")
    assert not capable and "tick Vision" in reason
    shell.send(type="settings.save", id=1, provider="magnitude", llm_vision=True)
    assert shell.engine.cfg.llm_vision is True
    assert vision_state(shell.engine.cfg, provider="magnitude") == (True, "")
    assert shell.engine.llm_status({})["vision"]["capable"] is True


def test_a_task_works_on_the_window_the_goal_names(monkeypatch):
    """CUA first: the open app the goal names is the target, not whatever has the keyboard (JevDive's bar)."""
    from jevdive import windows as win

    shell = Shell()
    opened = [
        win.Window(11, "Lemonade", 100),
        win.Window(22, "*notes - Notepad", 200),
        win.Window(33, "New Tab - Opera", 300),
    ]
    monkeypatch.setattr(win, "enumerate_windows", lambda: opened)
    monkeypatch.setattr("jevdive.context.foreground_handle", lambda: 11)
    monkeypatch.setattr("jevdive.context.window_process", lambda handle: {11: 100, 22: 200, 33: 300}.get(handle, 0))
    monkeypatch.setattr("jevdive.context.jevdive_in_front", lambda: False)
    assert shell.engine._decision_target("New tab in notepad") == (22, 200)
    assert shell.engine._decision_target("press the save button") == (11, 100)  # nothing named: the window in front


def test_a_task_whose_bar_took_the_keyboard_goes_back_to_the_window_the_user_was_in(monkeypatch):
    from jevdive import windows as win

    shell = Shell()
    shell.engine.context = {"window": "Notepad", "handle": 22}
    monkeypatch.setattr(win, "enumerate_windows", lambda: [win.Window(11, "JevDive", 100)])
    monkeypatch.setattr("jevdive.context.foreground_handle", lambda: 11)
    monkeypatch.setattr("jevdive.context.window_process", lambda handle: 200 if handle == 22 else 100)
    monkeypatch.setattr("jevdive.context.jevdive_in_front", lambda: True)
    assert shell.engine._decision_target("do the thing") == (22, 200)


def test_an_abstain_hands_the_task_to_the_screenshot_agent(monkeypatch):
    """CUA first, screenshots after: an abstain on the accessibility tree is not the end of the task."""
    import jevdive.decision as decision
    from jevdive.decision.runner import RunResult

    shell = Shell(replies=[reply(content="Opened a new tab in Notepad.")])

    class StubRunner:
        def __init__(self, *a, **k):
            pass

        def run(self, *a, **k):
            return RunResult("abstained", 1, "The model abstained", "jev", [])

    class StubDriver:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(decision, "DecisionRunner", StubRunner)
    monkeypatch.setattr(decision, "Driver", StubDriver)
    shell.engine._decision_work("New tab in notepad", 10, 20, True)
    events = shell.drain()
    assert any(e.get("phase") == "vision_fallback" for e in events)
    finished = [e for e in events if e["type"] == "finished"][-1]
    assert finished["answer"] == "Opened a new tab in Notepad."
    assert shell.client.requests  # the screenshot agent was asked


def test_a_decision_task_from_the_bar_does_not_fall_back_to_the_agent(monkeypatch):
    import jevdive.decision as decision
    from jevdive.decision.runner import RunResult

    shell = Shell(replies=[reply(content="should not be asked")])

    class StubRunner:
        def __init__(self, *a, **k):
            pass

        def run(self, *a, **k):
            return RunResult("abstained", 1, "The model abstained", "jev", [])

    class StubDriver:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(decision, "DecisionRunner", StubRunner)
    monkeypatch.setattr(decision, "Driver", StubDriver)
    shell.engine._decision_work("press Seven", 10, 20)
    finished = [e for e in shell.drain() if e["type"] == "finished"][-1]
    assert finished["answer"] == "I did not find anything to act on."
    assert not shell.client.requests


def test_fetching_models_for_a_plan_provider_asks_its_cli(monkeypatch):
    import jevdive.llm as llm

    shell = Shell()
    monkeypatch.setattr(llm, "list_cli_models", lambda provider: ["gpt-5-codex", "gpt-5.2-codex"])
    shell.send(type="models.list", id=1, provider="chatgpt")
    assert shell.reply_to(1) == {"type": "reply", "id": 1, "ok": True, "result": ["gpt-5-codex", "gpt-5.2-codex"]}


def test_a_cli_that_cannot_list_its_models_says_so(monkeypatch):
    shell = Shell()
    monkeypatch.setattr("jevdive.llm.list_cli_models", lambda provider: (_ for _ in ()).throw(ValueError("gemini-cli does not list its models - type the model name")))
    shell.send(type="models.list", id=1, provider="gemini-cli")
    reply_ = shell.reply_to(1)
    assert reply_["ok"] is False and "does not list its models" in reply_["error"]


def test_modelless_actions_off_sends_everything_through_the_chain():
    shell = Shell(replies=[reply(content="Done.")])
    shell.engine.cfg.modelless_actions = False
    asked = []
    shell.engine.quick = lambda text: asked.append(text) or "Opened chrome."
    shell.send(type="task.run", text="open chrome")
    assert shell.next("finished")["answer"] == "Done."
    assert asked == [] and shell.client.requests  # the quick path never ran: the model did


def test_modelless_actions_saves_from_the_decision_tab():
    shell = Shell()
    shell.send(type="settings.save", id=1, provider="openai", model="m", modelless_actions=False)
    shell.reply_to(1)
    assert shell.engine.cfg.modelless_actions is False
    assert shell.saved and shell.saved[-1].modelless_actions is False
    shell.send(type="settings.save", id=2, provider="openai", model="m", modelless_actions=True)
    shell.reply_to(2)
    assert shell.engine.cfg.modelless_actions is True


def test_modelless_actions_are_on_by_default():
    assert Config().modelless_actions is True


def test_prompt_engineering_asks_the_text_chain_for_the_prompt(monkeypatch):
    """"engineer a prompt for X": the LLM writes the prompt, it is typed into the app and copied."""
    import jevdive.composer as composer
    from jevdive.actions import Executor

    seen = {}

    def fake_compose(cfg, instruction, **kwargs):
        seen["instruction"] = instruction
        seen["context"] = kwargs.get("context")
        return {"text": "Build a login form with email and password fields.", "provider": "openai", "model": "m", "ms": 5, "switches": []}

    monkeypatch.setattr(composer, "compose", fake_compose)
    copies = []
    monkeypatch.setattr("pyperclip.copy", lambda text: copies.append(text))
    typed = []
    monkeypatch.setattr(Executor, "type_text", lambda self, text: typed.append(text))
    monkeypatch.setattr("jevdive.context.jevdive_in_front", lambda: False)
    shell = Shell()
    shell.engine.prompt_scope = lambda idea: "self"  # no decision model in a unit test
    shell.send(type="task.run", text="engineer a prompt for a login form")
    finished = shell.next("finished")
    assert typed == ["Build a login form with email and password fields."], "the prompt is typed into the app"
    assert "Build a login form" not in finished["answer"], "the bar does not repeat the prompt"
    assert seen["context"] == "a login form"
    from jevdive.engine import TEXT_WRITER
    assert seen["instruction"] == TEXT_WRITER  # the text itself, not a brief for an agent
    assert copies == ["Build a login form with email and password fields."]
    assert shell.client.requests == [], "prompt engineering never goes to the screenshot agent"


def test_a_failed_prompt_writes_says_so_instead_of_dying(monkeypatch):
    import jevdive.composer as composer

    def boom(*args, **kwargs):
        raise ValueError("no LLM provider is configured")

    monkeypatch.setattr(composer, "compose", boom)
    shell = Shell()
    shell.send(type="task.run", text="prompt: build a snake game")
    assert "could not write the prompt" in shell.next("finished")["answer"]


def test_a_model_error_names_what_went_wrong(monkeypatch):
    """The decision model's failure code alone (model_error) left the user with nothing to go on."""
    from jevdive.decision import models as dm

    class Broken:
        name = "typesafe"

        def score(self, request):
            raise RuntimeError("probability IDs do not match the candidate IDs")

    wire = {"schema": dm.REQUEST_SCHEMA, "goal": "x", "capture_id": "c", "regions": [], "history": [],
            "candidates": [{"id": "reobserve", "description": "look again"}, {"id": "abstain", "description": "give up"}]}
    from jevdive.decision.request import REQUEST_SCHEMA, validate_request

    wire["schema"] = REQUEST_SCHEMA
    result = dm.choose(Broken(), dm.DecisionRequest.from_validated(validate_request(wire)))
    assert result.kind == "error" and result.reason == "model_error"
    assert "probability IDs do not match" in (result.detail or "")
