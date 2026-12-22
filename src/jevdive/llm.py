"""One client for every provider: the OpenAI-compatible chat completions API, or a vendor CLI."""

from __future__ import annotations

from jevdive.config import Config


def make_client(cfg: Config):
    from jevdive.bridges import BACKENDS, CliClient

    if cfg.provider in BACKENDS:
        backend = BACKENDS[cfg.provider]
        return backend.client(backend) if backend.client else CliClient(backend)
    from openai import OpenAI

    base_url, _, key = cfg.resolve()
    return OpenAI(base_url=base_url, api_key=key, timeout=120)


def list_models(base_url: str, api_key: str) -> list[str]:
    """Model ids the endpoint offers to this key, for the settings picker."""
    from openai import OpenAI

    client = OpenAI(base_url=base_url, api_key=api_key or "not-needed", timeout=15)
    return sorted(m.id for m in client.models.list())


def make_stt_client(cfg: Config):
    from openai import OpenAI

    base_url, key = cfg.resolve_stt()
    return OpenAI(base_url=base_url, api_key=key, timeout=60)
