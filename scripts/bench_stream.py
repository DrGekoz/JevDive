"""Time to the first and last action of a three-action turn, offline, with a stand-in model.

Run from the repository root: python scripts/bench_stream.py

The stand-in starts writing after FIRST_TOKEN s, then writes a token every TOKEN s, ARG_TOKENS
tokens per call, on a wall clock (a real server keeps writing while JevDive acts). Each action
takes ACTION s. Asked without stream=True it answers in one piece once the whole reply is written.
"""

import json
import statistics
import sys
import time
from types import SimpleNamespace as NS

sys.path[:0] = ["src", "tests"]
from conftest import make_shot  # noqa: E402

from jevdive.agent import Agent  # noqa: E402
from jevdive.tools import ToolBox  # noqa: E402

FIRST_TOKEN, TOKEN, ARG_TOKENS, ACTION = 0.8, 0.012, 25, 0.15
CALLS = [("click", {"x": 10, "y": 10}), ("type_text", {"text": "weather in paris"}), ("press_keys", {"keys": ["enter"]})]
RUNS = 10


def _call_chunk(index, id=None, name=None, arguments=""):
    piece = NS(index=index, id=id, function=NS(name=name, arguments=arguments))
    return NS(choices=[NS(delta=NS(content=None, tool_calls=[piece]))])


class Model:
    """Acts the first turn with CALLS, then answers "Done."."""

    def __init__(self):
        self.turns = 0
        self.chat = NS(completions=NS(create=self.create))

    def create(self, stream=False, **_):
        self.turns += 1
        calls = CALLS if self.turns == 1 else []
        if stream:
            return self._chunks(calls)
        time.sleep(FIRST_TOKEN + TOKEN * ARG_TOKENS * max(len(calls), 1))
        tool_calls = [NS(id=f"c{i}", type="function", function=NS(name=name, arguments=json.dumps(args)))
                      for i, (name, args) in enumerate(calls)]
        return NS(choices=[NS(message=NS(content=None if calls else "Done.", tool_calls=tool_calls))])

    def _chunks(self, calls):
        start, due = time.perf_counter(), FIRST_TOKEN

        def wait(seconds):  # sleep only until the chunk is due, however long the reader took
            nonlocal due
            due += seconds
            time.sleep(max(0.0, start + due - time.perf_counter()))

        wait(0)
        if not calls:
            wait(TOKEN * ARG_TOKENS)
            yield NS(choices=[NS(delta=NS(content="Done.", tool_calls=None))])
            return
        for i, (name, args) in enumerate(calls):
            text = json.dumps(args)
            yield _call_chunk(i, id=f"c{i}", name=name)
            for ch in text:
                wait(TOKEN * ARG_TOKENS / len(text))
                yield _call_chunk(i, arguments=ch)


class Hands:
    """An executor whose every action takes ACTION seconds; notes when each one finished."""

    def __init__(self):
        self.start = time.perf_counter()
        self.done_at = []

    def _act(self, *_, **__):
        time.sleep(ACTION)
        self.done_at.append((time.perf_counter() - self.start) * 1000)

    click = type_text = press = scroll = open = _act


def main():
    first, last = [], []
    for _ in range(RUNS):
        hands = Hands()
        agent = Agent(Model(), "m", ToolBox(hands, capture=make_shot, sleep=lambda s: None), settle_seconds=0)
        hands.start = time.perf_counter()
        agent.run("search the weather in paris", look=False)
        assert len(hands.done_at) == len(CALLS), hands.done_at
        first.append(hands.done_at[0])
        last.append(hands.done_at[-1])
    print(f"first action done p50 {statistics.median(first):.0f} ms   last action done p50 {statistics.median(last):.0f} ms")


if __name__ == "__main__":
    main()
