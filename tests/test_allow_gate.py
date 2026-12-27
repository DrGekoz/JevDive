"""The voice Allow gate in the engine: spoken answers approve, refuse, or are ignored."""

from __future__ import annotations

import threading

from test_engine import Shell


def answer_by_voice(shell, *said):
    """Open an Allow prompt, speak the given sentences into it, and return the answer."""
    result = {}
    thread = threading.Thread(target=lambda: result.update(ok=shell.engine.ask("Press Delete")), daemon=True)
    thread.start()
    prompt = shell.next("confirm")
    assert prompt["text"] == "Press Delete"
    for text in said:
        shell.engine._stt_event({"type": "partial", "text": text})
        shell.engine._stt_event({"type": "final", "text": text})
    thread.join(3)
    assert not thread.is_alive(), "the prompt never got an answer"
    return result.get("ok")


def test_a_destructive_action_proceeds_when_i_say_granted():
    shell = Shell()
    assert answer_by_voice(shell, "grant", "granted") is True


def test_saying_no_refuses_and_nothing_is_dispatched():
    shell = Shell()
    assert answer_by_voice(shell, "n", "no") is False
    assert shell.executor.calls == []


def test_custom_words_added_in_settings_work_after_save():
    shell = Shell()
    shell.send(type="settings.save", id=1, provider="openai", voice_allow_words="go for it, ship it")
    assert shell.reply_to(1)["ok"] is True
    assert shell.engine.cfg.voice_allow_words == "go for it, ship it"
    assert answer_by_voice(shell, "go for", "go for it") is True


def test_speech_heard_before_the_prompt_appeared_never_approves(monkeypatch):
    shell = Shell()
    # The stale final can still reach normal task routing. This test exercises
    # voice approval, so it must not run a real decision against the desktop.
    monkeypatch.setattr(shell.engine, "run_decision", lambda msg: None)
    shell.engine._stt_event({"type": "partial", "text": "grant"})  # spoken before the prompt
    result = {}
    thread = threading.Thread(target=lambda: result.update(ok=shell.engine.ask("Press Delete")), daemon=True)
    thread.start()
    shell.next("confirm")
    shell.engine._stt_event({"type": "final", "text": "granted"})
    assert shell.engine._voice_gate_open is True  # the prompt is still waiting
    shell.send(type="task.confirm", ok=False)
    thread.join(3)
    assert result.get("ok") is False


def test_an_unrelated_sentence_leaves_the_prompt_waiting():
    shell = Shell()
    result = {}
    thread = threading.Thread(target=lambda: result.update(ok=shell.engine.ask("Press Delete")), daemon=True)
    thread.start()
    shell.next("confirm")
    shell.engine._stt_event({"type": "partial", "text": "ban"})
    shell.engine._stt_event({"type": "final", "text": "banana"})
    assert thread.is_alive() and shell.engine._voice_gate_open is True
    shell.engine._stt_event({"type": "partial", "text": "yes"})
    shell.engine._stt_event({"type": "final", "text": "yes"})
    thread.join(3)
    assert result.get("ok") is True
