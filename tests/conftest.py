from types import SimpleNamespace

import pytest
from PIL import Image

from jevdive.screen import Screenshot


def build_gguf(*tensors, version=3, truncate=0):
    """Bytes for a GGUF header and the tensor data it describes, optionally cut short.

    Each tensor is (name, dims, ggml_type); the data section is padded to the alignment,
    so a header with no tensors is a complete 32-byte file.
    """
    import struct

    from jevdive.gguf import GGML_TYPES

    head = bytearray(b"GGUF")
    head += struct.pack("<I", version)
    head += struct.pack("<Q", len(tensors))
    head += struct.pack("<Q", 0)  # no metadata
    offset = 0
    for name, dims, type_id in tensors:
        head += struct.pack("<Q", len(name)) + name.encode()
        head += struct.pack("<I", len(dims))
        for dim in dims:
            head += struct.pack("<Q", dim)
        head += struct.pack("<I", type_id)
        head += struct.pack("<Q", offset)
        per_block, block_bytes = GGML_TYPES[type_id]
        count = 1
        for dim in dims:
            count *= dim
        offset += (count // per_block) * block_bytes
    data_start = -(-len(head) // 32) * 32
    total = data_start + offset
    return bytes(head).ljust(total, b"\0")[: total - truncate]


class FakeExecutor:
    def __init__(self):
        self.calls = []
        self.last_pos = None

    def click(self, x, y, button="left", clicks=1):
        self.calls.append(("click", x, y, button, clicks))

    def drag(self, *a):
        self.calls.append(("drag", *a))

    def scroll(self, amount, x=None, y=None):
        self.calls.append(("scroll", amount, x, y))

    def type_text(self, text):
        self.calls.append(("type", text))

    def press(self, keys):
        self.calls.append(("press", tuple(keys)))

    def open(self, target):
        self.calls.append(("open", target))


class FakeOverlay:
    def __init__(self):
        self.calls = []

    def point(self, x, y, label):
        self.calls.append(("point", x, y, label))

    def annotate(self, shape, geom, text, color):
        self.calls.append(("annotate", shape, geom, text, color))

    def say(self, text):
        self.calls.append(("say", text))

    def clear(self):
        self.calls.append(("clear",))

    def pulse(self, x, y):
        self.calls.append(("pulse", x, y))


class FakeTime:
    """A clock that moves only when something sleeps, so waits cost the tests nothing."""

    def __init__(self):
        self.now = 0.0

    def sleep(self, seconds):
        self.now += seconds

    def clock(self):
        return self.now


def make_shot(scale=2.0):
    return Screenshot(image=Image.new("RGB", (100, 50)), scale=scale, left=0, top=0)


def tool_call(id, name, arguments):
    return SimpleNamespace(id=id, type="function", function=SimpleNamespace(name=name, arguments=arguments))


def reply(content=None, calls=None, done=False):
    msg = SimpleNamespace(content=content, tool_calls=calls, done=done)
    return SimpleNamespace(choices=[SimpleNamespace(message=msg)])


class FakeClient:
    """Plays back scripted model replies and records every request."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.requests = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        import copy

        self.requests.append(copy.deepcopy(kwargs))
        return self.replies.pop(0)


@pytest.fixture(autouse=True)
def no_keychain(monkeypatch):
    """Tests must not read or write the developer's real OS keychain."""
    store = {}
    monkeypatch.setattr("jevdive.secrets.get_key", lambda name: store.get(name))
    monkeypatch.setattr("jevdive.secrets.set_key", lambda name, key: store.__setitem__(name, key) or True)
    return store


@pytest.fixture
def executor():
    return FakeExecutor()


@pytest.fixture
def overlay():
    return FakeOverlay()
