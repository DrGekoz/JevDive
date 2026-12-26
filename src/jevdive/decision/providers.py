"""Build the configured decision model, wrapped in its fallback chain."""

from __future__ import annotations

from typing import Callable

from .drex import DrexConfig, DrexDecisionModel, read_drex_config
from .fallback import FallbackChain, Switch
from .models import DecisionModel, MockDecisionModel
from .openjev import OpenJevConfig, OpenJevDecisionModel
from .typesafe import TypeSafeDecisionModel

PROVIDERS = ("mock", "kev", "cua-s1", "openjev", "drex", "typesafe")
DECISION_TIMEOUT_MS = 30_000


def provider_names(cfg) -> list[str]:
    """The primary provider followed by any configured fallbacks, in order, deduplicated."""
    primary = (getattr(cfg, "decision_provider", "") or "mock").strip().lower()
    extra = [name.strip().lower() for name in (getattr(cfg, "decision_fallback", "") or "").split(",") if name.strip()]
    names: list[str] = []
    for name in [primary, *extra]:
        if name and name not in names:
            names.append(name)
    return names


def build_provider(name: str, cfg) -> DecisionModel:
    """One provider by name. Raises ValueError for a name that is not a provider."""
    key = (name or "mock").strip().lower()
    if key == "mock":
        return MockDecisionModel()
    model = (getattr(cfg, "decision_model", "") or "").strip()
    if model == "kev":  # the config default; only the Kev server is called that
        model = ""
    if key in ("kev", "openjev"):
        base = (getattr(cfg, "decision_base_url", "") or "").strip()
        if not base and key == "kev":  # the port the managed Kev server was last seen on
            base = f"http://127.0.0.1:{int(getattr(cfg, 'kev_port', 0) or 0) or 8010}"
        if not base:
            raise ValueError("Set decision_base_url for the OpenJev-compatible endpoint")
        adapter = OpenJevDecisionModel(OpenJevConfig(base_url=base, model=model or "kev", timeout_ms=DECISION_TIMEOUT_MS))
        # The local Kev server and Cua-S1 speak the OpenJev protocol but are not OpenJev: a
        # failover must name the provider the user put in the chain, not the adapter class.
        adapter.name = key
        return adapter
    if key == "drex":
        config = read_drex_config()
        return DrexDecisionModel(
            DrexConfig(api_key=config.api_key, base_url=config.base_url, model=model or config.model, timeout_ms=config.timeout_ms)
        )
    if key == "cua-s1":
        base = (getattr(cfg, "decision_base_url", "") or "").strip() or "http://127.0.0.1:8012"
        adapter = OpenJevDecisionModel(OpenJevConfig(base_url=base, model="cua-s1", timeout_ms=DECISION_TIMEOUT_MS))
        adapter.name = key
        return adapter
    if key == "typesafe":
        return TypeSafeDecisionModel(model=model or "jev")
    raise ValueError(f"unknown decision provider {key!r} ({', '.join(PROVIDERS)})")


def build_decision_model(cfg, *, on_switch: Callable[[Switch], None] | None = None) -> DecisionModel:
    """The configured provider, or an ordered FallbackChain when fallbacks are set."""
    models = [build_provider(name, cfg) for name in provider_names(cfg)]
    if len(models) == 1:
        return models[0]
    return FallbackChain(models, on_switch=on_switch)
