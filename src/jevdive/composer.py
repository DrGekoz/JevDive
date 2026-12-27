"""The LLM text composer: the LLM writes the literal text; it never acts.

The decision loop's ``type-text`` candidate asks this for the text to type. It
walks the configured LLM chain (config ``llm_chain``, else the active provider)
and falls over on a classified provider failure, reusing the decision chain's
failure reasons and Switch records (``decision.fallback.run_chain``).

There is no code path from here to a cua-driver action: the composer returns a
string, and the decision runner is the only thing that types it, after the
Allow gate.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import Any, Callable, Iterable

from . import bridges, secrets
from .config import PRESETS, Config
from .decision.fallback import Switch, run_chain

SYSTEM = (
    "You write the exact text the user asked for and nothing else. "
    "Reply with the text only: no quotes, no explanation, no markdown, no code fences."
)
MAX_TEXT = 4000


@dataclass(frozen=True)
class ChainEntry:
    """One chain step: the provider and the model its Model field showed when it was added."""

    provider: str
    model: str = ""

    @property
    def name(self) -> str:  # fallback.Switch names a step by .name
        return self.provider


def parse_entry(raw: Any) -> ChainEntry:
    """'provider' or 'provider=model' (the model may be empty) as a ChainEntry."""
    provider, _, model = str(raw or "").partition("=")
    return ChainEntry(provider.strip().lower(), model.strip())


def chain_entries(cfg: Config) -> list[ChainEntry]:
    """The active provider first with its configured model, then llm_chain in order, one per provider."""
    entries: list[ChainEntry] = []
    seen: set[str] = set()
    active = (cfg.provider or "").strip().lower()
    if active:
        entries.append(ChainEntry(active, str(cfg.model or "").strip()))
        seen.add(active)
    extra = [part.strip() for part in (getattr(cfg, "llm_chain", "") or "").split(",") if part.strip()]
    for raw in extra:
        step = parse_entry(raw)
        if not step.provider or step.provider in seen:
            continue
        seen.add(step.provider)
        entries.append(step)
    return entries


def provider_names(cfg: Config) -> list[str]:
    """The active LLM provider first, then any llm_chain entries, deduplicated."""
    return [step.provider for step in chain_entries(cfg)]


def resolve_named(cfg: Config, provider: str, model: str = "") -> tuple[str, str, str]:
    """(base_url, model, api_key) for a named provider without changing the active one.

    For a CLI provider, base_url is empty and api_key is the marker "cli". An empty
    model uses the CLI's default; API providers use the preset or the loaded Magnitude model.
    """
    chosen = str(model or "").strip()
    active = provider == (cfg.provider or "").strip().lower()
    if provider in bridges.BACKENDS:
        return "", chosen or (cfg.model if active else "") or "", "cli"
    preset = PRESETS.get(provider)
    key = (
        (cfg.api_key if active else None)  # the same order as Config.resolve()
        or os.environ.get("JEVDIVE_API_KEY")
        or (os.environ.get(preset[2]) if preset and preset[2] else None)
        or secrets.get_key(provider)
        or "not-needed"
    )
    if preset is None:
        if provider != cfg.provider or not cfg.base_url or not (chosen or cfg.model):
            raise ValueError(f"provider {provider!r} is not set up for composing text")
        return cfg.base_url, chosen or cfg.model, key
    base, default_model, _ = preset
    model = chosen or (cfg.model if provider == cfg.provider else "") or default_model
    if not model and provider == "magnitude":
        from .magnitude import default_model as loaded

        model = loaded() or ""
    if not model:
        raise ValueError(f"Set `model` for provider {provider!r}")
    return (cfg.base_url if provider == cfg.provider and cfg.base_url else base), model, key


def chain_choices(cfg: Config) -> list[str]:
    """Every name the LLM chain may hold: API presets, vendor CLIs, then the active custom provider."""
    names = list(PRESETS)
    names.extend(name for name in bridges.BACKENDS if name not in names)
    active = (cfg.provider or "").strip().lower()
    if active and active not in names:
        names.append(active)
    return names


def set_chain(cfg: Config, names: Iterable[str]) -> list[str]:
    """Store the composer's chain: the active provider is always first, `llm_chain` holds the rest."""
    allowed = chain_choices(cfg)
    active = (cfg.provider or "").strip().lower()
    extras: list[str] = []
    seen: set[str] = set()
    for raw in names:
        step = parse_entry(raw)
        if not step.provider or step.provider == active or step.provider in seen:
            continue
        if step.provider not in allowed:
            raise ValueError(f"unknown LLM provider {step.provider!r}")
        seen.add(step.provider)
        extras.append(f"{step.provider}={step.model}" if step.model else step.provider)
    cfg.llm_chain = ",".join(extras)
    return provider_names(cfg)


def classified(error: BaseException) -> BaseException:
    """Map SDK and CLI failures onto errors understood by ``fallback.classify``."""
    from .decision.openjev import OpenJevError

    kind = type(error).__name__
    status = getattr(error, "status_code", None)
    if kind in ("APITimeoutError", "Timeout", "TimeoutError"):
        return OpenJevError("timeout", f"the LLM request timed out: {error}")
    if kind in ("APIConnectionError", "ConnectionError"):
        return ConnectionError(f"the LLM endpoint could not be reached: {error}")
    if isinstance(status, int) and status > 0:
        return OpenJevError("http_error", f"HTTP {status} from the LLM: {error}")
    if kind.startswith("API") and kind.endswith("Error"):
        return OpenJevError("invalid_response", f"the LLM call failed: {error}")
    if type(error) is RuntimeError:  # CLI failures are plain RuntimeErrors, not SDK errors
        message = str(error)
        lowered = message.lower()
        if "not installed" in lowered:
            return OpenJevError("setup", message)
        if any(word in lowered for word in ("gave no answer", "timeout", "timed out")):
            return OpenJevError("timeout", message)
        return OpenJevError("transport", message)
    return error


def make_client(cfg: Config, provider: str, model: str = "") -> tuple[Any, str]:
    base, chosen, key = resolve_named(cfg, provider, model)
    if provider in bridges.BACKENDS:
        return bridges.TextClient(bridges.BACKENDS[provider]), chosen

    from openai import OpenAI

    return OpenAI(base_url=base, api_key=key, timeout=60), chosen


def compose(
    cfg: Config,
    instruction: str,
    *,
    context: str = "",
    chain: Iterable[str] | None = None,
    on_switch: Callable[[Switch], None] | None = None,
    max_tokens: int = 400,
    temperature: float = 0.4,
    image: str | None = None,
    model_vision: bool | None = None,
    system: str | None = None,
    context_label: str = "Context (do not repeat it)",
) -> dict:
    """Ask the LLM chain for the literal text; fail over when a provider fails.

    `image` is a data URL (Screenshot.data_url()): the instruction is then sent as content parts so
    the model reads the picture. Every provider in the chain re-checks the capability, so an image
    request never silently becomes a text-only question.
    """
    steps = [parse_entry(raw) for raw in chain] if chain else chain_entries(cfg)
    steps = [step for step in steps if step.provider]
    if not steps:
        raise ValueError("no LLM provider is configured")
    if image:
        from jevdive.llm import require_vision, vision_state

        active = (cfg.provider or "").strip().lower()

        def sees(name: str) -> bool:
            # `model_vision` describes the model that is actually loaded, so it only answers for the active provider
            return vision_state(cfg, provider=name, model_vision=model_vision if name == active else None)[0]

        blind = [step.provider for step in steps if not sees(step.provider)]
        steps = [step for step in steps if sees(step.provider)]
        if not steps:  # nothing in the chain can see the image: name the provider it would have used
            require_vision(cfg, provider=blind[0] if blind else None, model_vision=model_vision)

    def turn(text: str) -> dict:
        if image:
            return {
                "role": "user",
                "content": [
                    {"type": "text", "text": text},
                    {"type": "image_url", "image_url": {"url": image}},
                ],
            }
        return {"role": "user", "content": text}

    def attempt(step: ChainEntry) -> dict:
        provider, model = step.provider, step.model
        client, model = make_client(cfg, provider, model)
        messages: list[dict[str, Any]] = [{"role": "system", "content": system or SYSTEM}]
        if context:
            messages.append({"role": "user", "content": f"{context_label}: {context[:2000]}"})
        messages.append(turn(instruction))
        started = time.perf_counter()
        extra: dict[str, Any] = {}
        if provider == "magnitude":
            # JevDive's own engine runs thinking models (thinking is on by default there) and the
            # composer only wants the literal text: without this the whole budget goes on reasoning
            extra["extra_body"] = {"reasoning": {"enabled": False}}
        try:
            response = client.chat.completions.create(
                model=model, messages=messages, max_tokens=max_tokens, temperature=temperature, **extra
            )
        except Exception as error:  # the SDK's own errors mean nothing to fallback.classify() as they are
            raise classified(error) from error
        text = _clean(response.choices[0].message.content or "")
        if not text:
            raise ValueError("the LLM returned no text")
        return {
            "text": text[:MAX_TEXT],
            "provider": provider,
            "model": str(getattr(response, "model", "") or model),
            "ms": round((time.perf_counter() - started) * 1000),
        }

    switches: list[Switch] = []

    def switched(switch: Switch) -> None:
        switches.append(switch)
        if on_switch is not None:
            on_switch(switch)

    result = run_chain(steps, attempt, on_switch=switched)
    result["switches"] = [switch.to_wire() for switch in switches]
    return result


def _clean(text: str) -> str:
    """Strip a code fence if the model wrapped its answer in one."""
    value = text.strip()
    if value.startswith("```") and value.endswith("```") and len(value) > 6:
        lines = value.splitlines()[1:-1]
        value = "\n".join(lines).strip()
    return value
