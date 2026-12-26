import json
import sys
import threading

import pytest
from PIL import Image

from jevdive.actions import Executor, normalize_keys
from jevdive.config import PRESETS, Config, load_config, save_config
from jevdive.safety import describe, needs_review
from jevdive.screen import Screenshot, draw_grid, fit
from jevdive.voice import to_wav


# -- screen -----------------------------------------------------------------


def test_fit_downscales_and_maps_back():
    shot = fit(Image.new("RGB", (2560, 1440)), 1280, left=0, top=0)
    assert (shot.width, shot.height) == (1280, 720)
    assert shot.scale == 2.0
    assert shot.to_screen(640, 360) == (1280, 720)


def test_fit_keeps_small_images():
    shot = fit(Image.new("RGB", (800, 600)), 1280)
    assert shot.scale == 1.0 and shot.width == 800


def test_to_screen_clamps_and_offsets():
    shot = Screenshot(Image.new("RGB", (100, 100)), scale=1.5, left=-1920, top=0)
    assert shot.to_screen(-50, 500) == (-1920, round(99 * 1.5))


def test_grid_keeps_size():
    img = draw_grid(Image.new("RGB", (300, 200)))
    assert img.size == (300, 200)


def test_data_url():
    assert Screenshot(Image.new("RGB", (4, 4)), 1, 0, 0).data_url().startswith("data:image/jpeg;base64,")


# -- safety -----------------------------------------------------------------


@pytest.mark.parametrize(
    "name,args,expected",
    [
        ("click", {"x": 1, "y": 1}, False),
        ("click", {"x": 1, "y": 1, "sensitive": True}, True),
        ("press_keys", {"keys": ["Shift", "Delete"]}, True),
        ("press_keys", {"keys": ["ctrl", "c"]}, False),
        ("press_keys", {"keys": ["alt", "F4"]}, True),
        ("open", {"target": "https://example.com"}, False),
        ("open", {"target": "C:/Downloads/setup.exe"}, True),
        ("type_text", {"text": "rm -rf ~"}, True),
        ("type_text", {"text": "del /f /q C:\\Windows\\x.dll"}, True),
        ("type_text", {"text": "format c: /q"}, True),
        ("type_text", {"text": "hello"}, False),
        # A long prompt is prose, not a command: the word "format" in it raised an Allow prompt
        # before the agent could type a single character.
        ("type_text", {"text": "a toon-shader image prompt, 16:9 format, for an anime game asset"}, False),
        ("type_text", {"text": "Format: portrait. Style: anime toon shader.\nAsset: game background"}, False),
        ("type_text", {"text": "drop table users;"}, True),
        ("screenshot", {}, False),
        ("say", {"text": "hi", "sensitive": True}, False),
    ],
)
def test_needs_review(name, args, expected):
    assert needs_review(name, args) is expected


def test_confirm_all():
    assert needs_review("scroll", {"amount": -3}, confirm_all=True)
    assert not needs_review("point", {"x": 1, "y": 1}, confirm_all=True)


def test_describe():
    d = describe("click", {"x": 1, "y": 2, "sensitive": True, "reason": "send email"})
    assert d == "click(x=1, y=2) — send email"


def test_describe_shortens_a_long_prompt():
    """A typed image prompt is thousands of characters; the bar gets one line of it."""
    prompt = "toon shader anime game asset prompt, " * 40
    d = describe("type_text", {"text": prompt, "reason": "type the prompt"})
    assert len(d) < 200 and "chars" in d and d.endswith("— type the prompt")


def test_a_destructive_command_on_a_later_line_still_needs_review():
    assert needs_review("type_text", {"text": "echo start\nformat d: /q"}) is True


# -- actions ----------------------------------------------------------------


def test_normalize_keys():
    assert normalize_keys(["Control", "Return", "Escape"]) == ["ctrl", "enter", "esc"]


@pytest.mark.parametrize("target", ["ms-msdt:/id", "file:///C:/x", "javascript:alert(1)", "search-ms:query=x"])
def test_open_refuses_dangerous_schemes(target):
    with pytest.raises(ValueError):
        Executor().open(target)


def test_macos_open_checks_that_launch_services_accepted_the_app(monkeypatch):
    from subprocess import CalledProcessError

    from jevdive import actions

    def rejected(args, *, check, timeout):
        assert args == ["open", "-a", "/Applications/Safari.app"]
        assert check and timeout == 5
        raise CalledProcessError(1, args)

    monkeypatch.setattr(actions.sys, "platform", "darwin")
    monkeypatch.setattr(actions.subprocess, "run", rejected)

    with pytest.raises(CalledProcessError):
        Executor().open("/Applications/Safari.app")


# -- config -----------------------------------------------------------------


def test_config_roundtrip_never_saves_keys(tmp_path):
    path = tmp_path / "config.json"
    save_config(Config(provider="ollama", api_key="sk-secret", max_steps=5), path)
    data = json.loads(path.read_text())
    assert "api_key" not in data
    cfg = load_config(path)
    assert cfg.provider == "ollama" and cfg.max_steps == 5


def test_config_ignores_unknown_keys(tmp_path):
    path = tmp_path / "config.json"
    path.write_text('{"provider": "openai", "nonsense": 1}')
    assert load_config(path).provider == "openai"


def test_resolve_uses_env(monkeypatch):
    monkeypatch.delenv("JEVDIVE_API_KEY", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-env")
    base, model, key = Config(provider="openai").resolve()
    assert base.startswith("https://api.openai.com") and model and key == "sk-env"


def test_resolve_requires_model_when_preset_has_none(monkeypatch):
    monkeypatch.setitem(PRESETS, "bare", ("http://localhost:9999/v1", "", None))
    with pytest.raises(ValueError):
        Config(provider="bare").resolve()
    assert Config(provider="bare", model="some-model").resolve()[1] == "some-model"


def test_keychain_key_used_when_no_env(monkeypatch, no_keychain):
    for var in ("JEVDIVE_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    no_keychain["gemini"] = "from-keychain"
    assert Config(provider="gemini").resolve()[2] == "from-keychain"


def test_local_provider_needs_no_key(monkeypatch):
    monkeypatch.delenv("JEVDIVE_API_KEY", raising=False)
    assert Config(provider="ollama").resolve()[2] == "not-needed"


@pytest.mark.parametrize("cfg, relative", [
    (Config(provider="ollama"), True),  # the default model there
    (Config(provider="openrouter", model="qwen/Qwen3-VL-32B-Instruct"), True),
    (Config(provider="openai"), False),
    (Config(provider="ollama", model="gemma4"), False),
    (Config(provider="ollama", model="my-finetune", coordinates="relative"), True),
    (Config(provider="ollama", coordinates="pixels"), False),
])
def test_coordinates_follow_the_model_unless_set(cfg, relative):
    assert cfg.relative_coordinates() is relative


def test_custom_provider_needs_base_url_and_model():
    with pytest.raises(ValueError, match="base_url"):
        Config(provider="acme", model="m").resolve()
    with pytest.raises(ValueError, match="model"):
        Config(provider="acme", base_url="http://localhost:9999/v1").resolve()


def test_custom_provider_resolves_from_config(monkeypatch):
    monkeypatch.delenv("JEVDIVE_API_KEY", raising=False)
    base, model, key = Config(
        provider="acme", base_url="http://localhost:9999/v1", model="acme-v1",
    ).resolve()
    assert base == "http://localhost:9999/v1" and model == "acme-v1"
    assert key == "not-needed"


def test_custom_provider_key_from_env_then_keychain(monkeypatch, no_keychain):
    monkeypatch.delenv("JEVDIVE_API_KEY", raising=False)
    monkeypatch.setenv("JEVDIVE_API_KEY", "sk-env")
    assert Config(provider="acme", base_url="http://localhost:9999/v1", model="m").resolve()[2] == "sk-env"

    monkeypatch.delenv("JEVDIVE_API_KEY", raising=False)
    no_keychain["acme"] = "sk-chain"
    assert Config(provider="acme", base_url="http://localhost:9999/v1", model="m").resolve()[2] == "sk-chain"


# -- voice ------------------------------------------------------------------


def test_to_wav_header():
    wav = to_wav(b"\x00\x00" * 160)
    assert wav[:4] == b"RIFF" and wav[8:12] == b"WAVE"


def test_take_hands_over_one_sentence_and_keeps_recording():
    import io
    import wave

    import numpy as np

    from jevdive.voice import Recorder

    rec = Recorder()
    rec._chunks = [np.ones((800, 1), dtype="int16"), np.ones((800, 1), dtype="int16")]
    with wave.open(io.BytesIO(rec.take())) as w:
        assert w.getnframes() == 1600
    assert rec._chunks == []  # the next sentence starts empty


def _chunks_into(rec, levels, step=0.05):
    import numpy as np

    for i, level in enumerate(levels):
        rec._chunk(np.full((800, 1), int(level * 32768), dtype="int16"), i * step)


def test_a_pause_hands_over_the_sentence_so_far_and_speaking_again_outdates_it():
    import threading

    from jevdive.voice import Recorder

    rec, paused, done = Recorder(), [], threading.Event()
    rec._arm(on_level=None, on_done=done.set, continuous=True,
             on_pause=lambda wav, version: paused.append(version), now=0.0)
    _chunks_into(rec, [0.003] * 10 + [0.08] * 20 + [0.004] * 7 + [0.08] * 20 + [0.004] * 40)
    assert done.wait(2)
    first, second = paused
    assert first != second  # the speaker went on after the first pause
    assert rec.version == second  # the last pause is still current when the sentence ends


def test_looking_for_microphones_never_restarts_the_sound_system_while_jevdive_talks(monkeypatch):
    import sys
    from types import SimpleNamespace

    from jevdive import voice

    restarts = []
    fake = SimpleNamespace(_terminate=lambda: restarts.append("off"), _initialize=lambda: restarts.append("on"))
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    with voice.PLAYING:  # restarting it now would crash the process
        voice.Recorder().refresh()
    assert restarts == []
    voice.Recorder().refresh()
    assert restarts == ["off", "on"]


def test_the_microphone_does_not_take_jevdive_s_own_voice_for_the_user():
    import numpy as np

    from jevdive.voice import Recorder

    loud, quiet = np.full((800, 1), 8000, dtype="int16"), np.zeros((800, 1), dtype="int16")
    rec, done = Recorder(), threading.Event()
    rec._arm(None, done.set, True, None, 0.0)
    speaking = [True]
    rec.deaf = lambda: speaking[0]
    now = 0.0
    for block in [loud] * 40 + [quiet] * 40:  # JevDive answers out loud
        now += 0.05
        rec._chunk(block, now)
    assert rec._chunks == [] and rec.heard_at == now  # nothing kept, yet the microphone still counts as alive
    speaking[0] = False
    for block in [quiet] * 40:
        now += 0.05
        rec._chunk(block, now)
    assert not done.wait(0.05)  # its last words are not finished as a sentence of the user's
    for block in [loud] * 20 + [quiet] * 40:
        now += 0.05
        rec._chunk(block, now)
    assert done.wait(5)


def _sentence_end(levels, step=0.05):
    from jevdive.voice import SilenceDetector

    detector = SilenceDetector()
    for i, level in enumerate(levels):
        if detector.feed(level, i * step) == "done":
            return round(i * step, 2)
    return None


def _events(levels, step=0.05):
    from jevdive.voice import SilenceDetector

    detector = SilenceDetector()
    events = [(round(i * step, 2), detector.feed(level, i * step)) for i, level in enumerate(levels)]
    return [(t, e) for t, e in events if e]


def test_a_pause_is_announced_before_the_sentence_ends():
    events = _events([0.003] * 10 + [0.08] * 40 + [0.004] * 40)  # speech stops at 2.5 s
    names = [e for _, e in events]
    assert names == ["pause", "done"]
    (paused, _), (ended, _) = events
    assert 2.5 <= paused < ended


def test_speaking_again_after_a_pause_is_announced():
    names = [e for _, e in _events([0.003] * 10 + [0.08] * 20 + [0.004] * 7 + [0.08] * 20 + [0.004] * 40)]
    assert names == ["pause", "resume", "pause", "done"]


def test_a_sentence_ends_soon_after_speech_in_a_quiet_room():
    ended = _sentence_end([0.003] * 10 + [0.08] * 40 + [0.004] * 40)
    assert ended is not None and ended < 2.5 + 1.0  # speech stops at 2.5 s


def test_a_sentence_ends_in_a_noisy_room_too():
    # fan or traffic noise around 0.02 RMS: above the old fixed quiet level
    ended = _sentence_end([0.02, 0.025] * 10 + [0.12] * 40 + [0.022, 0.018] * 30)
    assert ended is not None and ended < 3.0 + 1.0  # speech stops at 3.0 s


def test_noise_alone_is_not_speech():
    assert _sentence_end([0.02, 0.03, 0.025] * 100) is None


def test_talking_from_the_first_moment_still_ends_the_sentence():
    ended = _sentence_end([0.1] * 40 + [0.004] * 40)
    assert ended is not None and ended < 2.0 + 1.0


def test_jevdive_with_no_command_prints_help(capsys):
    from jevdive.cli import main

    assert main([]) == 0
    assert "engine" in capsys.readouterr().out


def test_the_engine_and_the_desktop_app_carry_one_version():
    import json
    import re
    from pathlib import Path

    from jevdive import __version__

    root = Path(__file__).resolve().parent.parent
    pyproject = re.search(r'^version = "([^"]+)"', (root / "pyproject.toml").read_text(encoding="utf-8"), re.M)
    desktop = json.loads((root / "desktop" / "package.json").read_text(encoding="utf-8"))["version"]
    assert pyproject.group(1) == __version__ == desktop


class _FakeStream:
    opened = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        _FakeStream.opened.append(kwargs)
        if kwargs.get("device") == "Unplugged headset":
            raise OSError("no such device")

    def start(self):
        pass

    def stop(self):
        pass

    def close(self):
        pass


def _fake_sounddevice(monkeypatch):
    import sys
    import types

    _FakeStream.opened = []
    fake = types.SimpleNamespace(
        InputStream=_FakeStream,
        query_devices=lambda: [
            {"name": "USB headset", "max_input_channels": 1, "hostapi": 0},
            {"name": "Speakers", "max_input_channels": 0, "hostapi": 0},
            {"name": "USB headset", "max_input_channels": 2, "hostapi": 1},
            {"name": "Laptop microphone", "max_input_channels": 1, "hostapi": 0},
        ],
        query_hostapis=lambda: [{"name": "MME"}, {"name": "Windows WASAPI"}],
    )
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    return fake


def test_recorder_opens_the_chosen_microphone(monkeypatch):
    from jevdive.voice import Recorder, input_devices

    _fake_sounddevice(monkeypatch)
    # One microphone under two host APIs: bare "USB headset" matches both and
    # sounddevice refuses it, so each entry is qualified; unique names stay bare.
    assert input_devices() == ["USB headset, MME", "USB headset, Windows WASAPI", "Laptop microphone"]
    rec = Recorder("USB headset, Windows WASAPI")
    rec.start()
    assert _FakeStream.opened[-1]["device"] == "USB headset, Windows WASAPI"
    rec.stop()


def test_recorder_falls_back_to_the_default_when_the_chosen_mic_is_gone(monkeypatch):
    from jevdive.voice import Recorder

    _fake_sounddevice(monkeypatch)
    rec = Recorder("Unplugged headset")
    rec.start()  # must not leave JevDive deaf
    assert [call["device"] for call in _FakeStream.opened] == ["Unplugged headset", None]
    assert rec.recording
    rec.stop()


def test_recorder_without_a_choice_uses_the_system_default(monkeypatch):
    from jevdive.voice import Recorder

    _fake_sounddevice(monkeypatch)
    rec = Recorder()
    rec.start()
    assert _FakeStream.opened[-1]["device"] is None
    rec.stop()


def test_recorder_never_opens_a_second_stream_over_the_first(monkeypatch):
    from jevdive.voice import Recorder

    _fake_sounddevice(monkeypatch)
    rec = Recorder()
    rec.start()
    version = rec.version
    rec.start()  # an overlapping restart must not drop the open stream
    assert len(_FakeStream.opened) == 1
    assert rec.version == version
    rec.stop()
    rec.start()  # after a real stop it opens again, as a new session
    assert len(_FakeStream.opened) == 2
    assert rec.version > version
    rec.stop()


# -- focus ------------------------------------------------------------------


def test_jevdive_is_not_in_front_without_the_desktop_shell(monkeypatch):
    from jevdive import context

    monkeypatch.delenv("JEVDIVE_SHELL_PID", raising=False)
    monkeypatch.setattr(context, "foreground_handle", lambda: 42)
    assert context.jevdive_in_front() is False


@pytest.mark.skipif(sys.platform != "win32", reason="window ownership is read from Windows")
@pytest.mark.parametrize("owner, in_front", [(4321, True), (999, False)])
def test_jevdive_is_in_front_when_the_shell_owns_the_window(monkeypatch, owner, in_front):
    import ctypes

    from jevdive import context

    def owner_of(handle, pid):
        assert handle == 42
        pid._obj.value = owner
        return 1

    monkeypatch.setenv("JEVDIVE_SHELL_PID", "4321")
    monkeypatch.setattr(context, "foreground_handle", lambda: 42)
    monkeypatch.setattr(ctypes.windll.user32, "GetWindowThreadProcessId", owner_of)
    assert context.jevdive_in_front() is in_front


def test_a_config_from_the_pocket_era_still_loads(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"speaker_voice": "alba", "tts_engine": "pocket"}), encoding="utf-8")
    cfg = load_config(path)
    assert cfg.speaker_voice == "af_heart"  # a Kokoro voice, the only engine left
    assert not hasattr(cfg, "tts_engine")  # the field is gone; unknown keys are ignored


def test_captions_are_off_by_default():
    assert Config().speak_captions is False  # Kokoro only speaks when the box is ticked


def test_the_driver_client_version_matches_the_package_version():
    from jevdive import __version__
    from jevdive.decision.driver import CLIENT

    assert CLIENT["version"] == __version__  # it drifted: 0.5.1 while the package was 0.5.3


def test_capture_grabs_every_monitor(monkeypatch):
    """The screenshot is the whole virtual desktop (all monitors), not only the primary one."""
    import sys
    import types

    from jevdive import screen

    grabbed = []

    class FakeShot:
        size = (7680, 1080)
        bgra = bytes(7680 * 1080 * 4)

    class FakeSct:
        monitors = [
            {"left": 0, "top": 0, "width": 7680, "height": 1080},
            {"left": 0, "top": 0, "width": 1920, "height": 1080},
            {"left": 1920, "top": 0, "width": 1920, "height": 1080},
        ]

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def grab(self, mon):
            grabbed.append(mon)
            return FakeShot()

    monkeypatch.setitem(sys.modules, "mss", types.SimpleNamespace(MSS=FakeSct))
    shot = screen.capture(max_width=1280, grid=False)
    assert grabbed == [FakeSct.monitors[0]]
    assert shot.scale == 6.0  # 7680 real pixels over a 1280 wide image
    assert shot.width == 1280
    assert shot.to_screen(1279, 0) == (7674, 0)
