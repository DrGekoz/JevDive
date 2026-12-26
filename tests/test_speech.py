import threading
import time

import pytest

from jevdive.config import Config
from jevdive.speech import MAX_SPOKEN, SAMPLE, Speaker, closing_caption, spoken


class FakeVoice:
    """Stands in for the speech model: one chunk of sound per word."""

    rate = 24000

    def __init__(self, gate=None):
        self.gate = gate  # when set, every word after the first waits for it
        self.said, self.names = [], []

    def prepare(self, name):
        if name == "gone":
            raise OSError("no such voice")

    def stream(self, text, stop, name):
        self.said.append(text)
        self.names.append(name)
        for i, word in enumerate(text.split()):
            if i and self.gate is not None:
                while not self.gate.is_set() and not stop.is_set():
                    time.sleep(0.005)
            if stop.is_set():
                return
            yield word


class FakeOutput:
    """Stands in for the loudspeaker."""

    def __init__(self):
        self.played, self.ended = [], []

    def __call__(self, rate):
        assert rate == FakeVoice.rate
        return self

    def start(self):
        pass

    def write(self, chunk):
        self.played.append(chunk)

    def stop(self):
        self.ended.append("finished")

    def abort(self):
        self.ended.append("cut off")

    def close(self):
        pass


def until(condition, timeout=5):
    end = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.005)


def speaker(voice, output):
    return Speaker(load=lambda: voice, open_output=output, echo_seconds=0)


def test_a_caption_is_played_to_the_end():
    voice, output = FakeVoice(), FakeOutput()
    s = speaker(voice, output)
    s.say("Notepad is open.")
    until(lambda: output.ended)
    assert output.played == ["Notepad", "is", "open."] and output.ended == ["finished"]
    until(lambda: not s.speaking)


def test_hush_cuts_it_off():
    voice, output = FakeVoice(threading.Event()), FakeOutput()
    s = speaker(voice, output)
    s.say("a very long answer")
    until(lambda: output.played)
    assert s.speaking
    s.hush()
    until(lambda: output.ended)
    assert output.played == ["a"] and output.ended == ["cut off"]
    until(lambda: not s.speaking)


def test_a_caption_is_not_cut_off_by_the_next_and_the_newest_is_said_after_it():
    voice, output = FakeVoice(threading.Event()), FakeOutput()
    s = speaker(voice, output)
    s.say("opening it")
    until(lambda: output.played)
    s.say("outdated")
    s.say("done")
    voice.gate.set()
    until(lambda: len(output.ended) == 2)
    time.sleep(0.05)
    assert output.played == ["opening", "it", "done"] and output.ended == ["finished", "finished"]


def test_hush_also_drops_what_was_waiting():
    voice, output = FakeVoice(threading.Event()), FakeOutput()
    s = speaker(voice, output)
    s.say("one two")
    until(lambda: output.played)
    s.say("waiting")
    s.hush()
    until(lambda: output.ended)
    time.sleep(0.05)
    assert output.played == ["one"] and voice.said == ["one two"]


def test_a_voice_can_be_heard_before_it_is_chosen():
    voice, output, states = FakeVoice(), FakeOutput(), []
    s = speaker(voice, output)
    s.preview("marius", states.append)
    until(lambda: states[-1:] == ["done"])
    assert voice.said == [SAMPLE] and states == ["loading", "speaking", "done"]
    s.say("hello")
    until(lambda: len(output.ended) == 2)
    assert voice.names == ["marius", "af_heart"]  # captions keep the saved voice
    s.voice = "marius"
    s.say("hello")
    until(lambda: len(output.ended) == 3)
    assert voice.names[-1] == "marius"


def test_hearing_another_voice_cuts_off_the_one_before():
    voice, output = FakeVoice(threading.Event()), FakeOutput()
    s = speaker(voice, output)
    s.preview("anna")
    until(lambda: output.played)
    s.preview("eve")
    until(lambda: output.ended)
    voice.gate.set()
    until(lambda: len(output.ended) == 2)
    assert output.ended == ["cut off", "finished"] and voice.names == ["anna", "eve"]


def test_a_voice_that_cannot_be_fetched_ends_the_preview():
    states = []
    speaker(FakeVoice(), FakeOutput()).preview("gone", states.append)
    until(lambda: states[-1:] == ["done"])
    assert "speaking" not in states


def test_a_voice_that_does_not_load_is_not_fatal():
    def broken():
        raise OSError("no network")

    s = Speaker(load=broken, open_output=FakeOutput(), echo_seconds=0)
    s.say("hello")
    s.warm()
    assert not s.speaking


@pytest.mark.parametrize("text, said", [
    ("**Done.** Open `notes.txt` now", "Done. Open notes.txt now"),
    ("See [the guide](https://example.com/a?b=c).", "See the guide."),
    ("It is at https://example.com/very/long?x=1 today", "It is at a link today"),
    ("- one\n- two\n\n# Title", "one\ntwo\nTitle"),
    ("```\nrm -rf /\n```", ""),
    ("الملف مفتوح الآن", ""),  # the voice speaks English; anything else would come out as noise
    ("", ""),
])
def test_only_what_sounds_right_is_spoken(text, said):
    assert spoken(text) == said


@pytest.mark.parametrize("answer, captions, shown", [
    ("I've opened Excel for you.", [], "I've opened Excel for you."),
    ("It is three o'clock.", ["Looking at the clock."], "It is three o'clock."),
    ("Done.", [], "Done."),
    ("Done.", ["I am JevDive. How can I help?"], ""),  # adds nothing to what was just said
    ("Opened it.", ["Opened it."], ""),
    ("", [], ""),
])
def test_the_answer_becomes_the_last_caption_unless_it_adds_nothing(answer, captions, shown):
    assert closing_caption(answer, captions) == shown


def test_a_long_caption_stops_at_the_end_of_a_sentence():
    text = spoken("This is a sentence. " * 100)
    assert len(text) <= MAX_SPOKEN and text.endswith("sentence.")


def test_kokoro_is_the_only_speaking_engine(monkeypatch, tmp_path):
    from jevdive import speech

    # Pin the bundled list: on a machine with the voice pack downloaded the answer is the pack instead.
    monkeypatch.setattr(speech, "_kokoro_dir", lambda: tmp_path)
    monkeypatch.setattr(speech, "_pack_cache", None)
    assert speech.voices_for() == speech.KOKORO_VOICES
    assert len(speech.voices_for()) == 28 and "af_heart" in speech.voices_for()
    assert not hasattr(speech, "PocketVoice") and not hasattr(speech, "available_for")


def test_make_speaker_is_none_without_kokoro(monkeypatch):
    from jevdive import speech

    monkeypatch.setattr(speech, "kokoro_available", lambda: False)
    assert speech.make_speaker(Config(speak_captions=False)) is None


def test_make_speaker_loads_kokoro_and_keeps_the_chosen_voice(monkeypatch):
    from jevdive import speech

    monkeypatch.setattr(speech, "kokoro_available", lambda: True)
    monkeypatch.setattr(speech, "KokoroVoice", lambda: FakeVoice())
    s = speech.make_speaker(Config(speak_captions=False, speaker_voice="am_adam"))
    assert isinstance(s, Speaker) and s.voice == "am_adam"


def test_the_packaged_engine_builds_in_the_speaking_extra():
    """The installed app speaks from the frozen engine, so its build must carry kokoro, not just the venv."""
    from pathlib import Path

    script = (Path(__file__).resolve().parents[1] / "packaging" / "build_engine.ps1").read_text(encoding="utf-8")
    assert '".[voice,speak,typesafe]"' in script
    for module in ("kokoro_onnx", "phonemizer", "espeakng_loader"):
        assert f"--collect-all {module}" in script


def test_the_packaged_engine_builds_in_the_typesafe_extra():
    """Without the SDK in the frozen engine every decision answers 'the TypeSafe SDK is not installed'."""
    from pathlib import Path

    script = (Path(__file__).resolve().parents[1] / "packaging" / "build_engine.ps1").read_text(encoding="utf-8")
    assert "--collect-all typesafe_sdk" in script
    assert "typesafe" in script.split("pip install -e", 1)[1].splitlines()[0]
