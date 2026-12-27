"""An ordered fallback chain for decision providers.

A task keeps going when the provider it is talking to fails: a transport error,
HTTP 402 (out of credit), 429 (rate limited), a timeout, a malformed answer or a
setup error (missing key, bad URL, no GPU) moves the chain to the next provider
on the very next step, and the goal and history carry over because they live in
the request, not in the provider.

What is NOT a provider failure stays put: ``abstain``, ``reobserve`` and a low
confidence answer are valid answers, so the runner handles them exactly as before
and the active provider does not change. ``OptionLimitError`` (too many
candidates for the model) is the caller's problem, not the provider's, so it is
not failed over either.

Every switch is recorded with from/to/reason/time and reported to ``on_switch``
so the UI can show the active provider and the switch log.
"""

from __future__ import annotations

import json
import re
import socket
import time
import urllib.error
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping

from .models import DecisionModel, DecisionRequest, ModelScores, OptionLimitError, choose
from .openjev import OpenJevError

FAILURE_REASONS = ("setup", "transport", "timeout", "rate_limit", "quota", "malformed")

_HTTP_STATUS = re.compile(r"HTTP (\d{3})")
_QUOTA_WORDS = ("quota", "credit", "insufficient", "exhausted", "billing", "payment")


def classify(error: BaseException) -> str | None:
    """Why a provider failed, or None when it is not a provider failure."""
    if isinstance(error, OptionLimitError):
        return None
    kind = type(error).__name__
    if kind in ("GpuError", "MagnitudeError"):
        return "setup"
    if isinstance(error, OpenJevError):
        code = error.code
        text = str(error)
        if code == "timeout":
            return "timeout"
        if code in ("setup", "missing_base_url", "invalid_url", "insecure_credentials"):
            return "setup"
        if code in ("invalid_response", "response_too_large"):
            return "malformed"
        if code == "http_error":
            match = _HTTP_STATUS.search(text)
            status = int(match.group(1)) if match else 0
            lowered = text.lower()
            if status == 402 or any(word in lowered for word in _QUOTA_WORDS):
                return "quota"
            if status == 429:
                return "rate_limit"
            if status in (401, 403):
                return "setup"
            return "transport"
        return "transport"
    if isinstance(error, (TimeoutError, socket.timeout)):
        return "timeout"
    if isinstance(error, urllib.error.URLError):
        reason = getattr(error, "reason", None)
        if isinstance(reason, (TimeoutError, socket.timeout)):
            return "timeout"
        return "transport"
    if isinstance(error, ConnectionError):
        return "transport"
    if isinstance(error, (KeyError, TypeError, AttributeError, json.JSONDecodeError)):
        return "malformed"
    if isinstance(error, ValueError):
        text = str(error).lower()
        if "not set" in text or "api key" in text or "base_url" in text or "not installed" in text:
            return "setup"
        return "malformed"
    return None


@dataclass(frozen=True)
class Switch:
    """One failover: who handed over to whom, why, and when."""

    at: float
    from_provider: str
    to_provider: str
    reason: str
    detail: str = ""

    def to_wire(self) -> dict[str, Any]:
        return {
            "at": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(self.at)),
            "from": self.from_provider,
            "to": self.to_provider,
            "reason": self.reason,
            "detail": self.detail,
        }


class _Fixed:
    """A DecisionModel that returns given scores, so the vendored validator can check them."""

    def __init__(self, name: str, scores: ModelScores) -> None:
        self.name = name
        self._scores = scores

    def score(self, request: DecisionRequest) -> ModelScores:
        return self._scores


class FallbackChain:
    """Try providers in order; fail over on provider failures, never on valid answers."""

    name = "chain"

    def __init__(
        self,
        providers: Iterable[DecisionModel],
        *,
        on_switch: Callable[[Switch], None] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        ordered = tuple(p for p in providers if p is not None)
        if not ordered:
            raise ValueError("a fallback chain needs at least one provider")
        self.providers = ordered
        self.switches: list[Switch] = []
        self._index = 0
        self._on_switch = on_switch
        self._clock = clock

    @property
    def active(self) -> DecisionModel:
        return self.providers[self._index]

    @property
    def active_name(self) -> str:
        return str(getattr(self.active, "name", "unknown"))

    def reset(self) -> None:
        """Start the next task from the first provider again."""
        self._index = 0

    def _switch(self, index: int, reason: str, error: BaseException) -> int:
        current = self.providers[index]
        following = self.providers[index + 1]
        switch = Switch(
            at=self._clock(),
            from_provider=str(getattr(current, "name", "unknown")),
            to_provider=str(getattr(following, "name", "unknown")),
            reason=reason,
            detail=str(error)[:200],
        )
        self.switches.append(switch)
        self._index = index + 1
        if self._on_switch is not None:
            self._on_switch(switch)
        return index + 1

    def score(self, request: DecisionRequest) -> ModelScores:
        index = self._index
        last = len(self.providers) - 1
        while index <= last:
            provider = self.providers[index]
            try:
                scores = provider.score(request)
            except Exception as error:
                if classify(error) is None or index == last:
                    raise
                index = self._switch(index, classify(error) or "transport", error)
                continue
            verdict = choose(_Fixed(str(getattr(provider, "name", "unknown")), scores), request)
            if verdict.kind == "error":
                if verdict.reason == "option_limit":
                    raise OptionLimitError("the request offered more candidates than the model supports")
                if index == last:
                    self._index = index
                    return scores  # let choose() report the malformed answer
                index = self._switch(index, "malformed", ValueError("malformed decision scores"))
                continue
            self._index = index
            return scores
        raise RuntimeError("the fallback chain ran out of providers")


def run_chain(
    providers: Iterable[Any],
    call: Callable[[Any], Any],
    *,
    on_switch: Callable[[Switch], None] | None = None,
    clock: Callable[[], float] = time.time,
) -> Any:
    """Call ``call(provider)`` down an ordered list; a classified failure moves to the next.

    This is the same failover rule as FallbackChain, for work that is not a
    DecisionModel.score() call (the LLM text composer): a setup, transport,
    timeout, rate-limit, quota or malformed failure advances, anything else is
    raised, and the last provider's error propagates.
    """
    ordered = tuple(providers)
    if not ordered:
        raise ValueError("a fallback chain needs at least one provider")
    last = len(ordered) - 1
    for index, provider in enumerate(ordered):
        try:
            return call(provider)
        except Exception as error:
            reason = classify(error)
            if reason is None or index == last:
                raise
            switch = Switch(
                at=clock(),
                from_provider=str(getattr(provider, "name", provider)),
                to_provider=str(getattr(ordered[index + 1], "name", ordered[index + 1])),
                reason=reason,
                detail=str(error)[:200],
            )
            if on_switch is not None:
                on_switch(switch)
    raise RuntimeError("the fallback chain ran out of providers")


def chain_names(chain: FallbackChain) -> list[str]:
    return [str(getattr(p, "name", "unknown")) for p in chain.providers]
