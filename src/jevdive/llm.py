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


def vision_state(cfg: Config, *, provider: str | None = None, model_vision: bool | None = None) -> tuple[bool, str]:
    """Whether this provider reads an image, and why not when it does not.

    A preset whose default model is a VL model is capable by name; a provider whose model is only
    known at runtime (Magnitude, ollama, lmstudio, a custom endpoint) is capable because its loaded
    model says so (`model_vision`) or because the user marked the provider capable (`llm_vision`).
    """
    from jevdive.bridges import BACKENDS
    from jevdive.config import VISION_PRESETS

    name = (provider or cfg.provider or "").strip().lower()
    if not name:
        return False, "no LLM provider is configured"
    if getattr(cfg, "decision_images", False):
        return False, "Jev with images is on: the LLM is conversational only (turn it off in Decision Model)"
    if name in VISION_PRESETS:
        return True, ""
    if name in BACKENDS:  # the vendor's CLI takes the image as a file argument, so it is not text-blind
        return True, ""
    if model_vision:
        return True, ""
    if cfg.llm_vision:
        return True, ""
    return False, f"{name} is not marked vision-capable: tick Vision for it in the LLM tab"


def require_vision(cfg: Config, *, provider: str | None = None, model_vision: bool | None = None) -> None:
    """Refuse an image request on a text-only provider by name - never answer from text alone."""
    capable, reason = vision_state(cfg, provider=provider, model_vision=model_vision)
    if not capable:
        raise ValueError(reason)


def list_models(base_url: str, api_key: str, provider: str = "") -> list[str]:
    """Model ids the endpoint offers to this key, for the settings picker."""
    name = (provider or "").strip().lower()
    if name == "anthropic":
        # Anthropic's /v1/models is not the OpenAI shape: x-api-key, not a bearer token.
        import httpx

        url = base_url.rstrip("/") + "/models"
        response = httpx.get(url, headers={"x-api-key": api_key, "anthropic-version": "2023-06-01"}, timeout=15)
        response.raise_for_status()
        return sorted(str(item.get("id")) for item in response.json().get("data", []) if isinstance(item, dict) and item.get("id"))
    from openai import OpenAI

    client = OpenAI(base_url=base_url, api_key=api_key or "not-needed", timeout=15)
    return sorted(m.id for m in client.models.list())


def list_cli_models(provider: str) -> list[str]:
    """The models a subscription CLI offers: each CLI is asked in its own way."""
    name = (provider or "").strip().lower()
    if name == "chatgpt":
        from jevdive.codex_server import AppServer

        rpc = AppServer()
        try:
            listed = rpc.call("model/list", {})
        finally:
            rpc.close()
        rows = listed.get("data") if isinstance(listed, dict) else listed
        return sorted({str(row.get("id") or row.get("model")) for row in rows or [] if isinstance(row, dict)} - {"None"})
    if name == "opencode":
        import shutil
        import subprocess

        exe = shutil.which("opencode")
        if not exe:
            raise ValueError("opencode is not installed")
        done = subprocess.run([exe, "models"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if done.returncode != 0:
            raise ValueError((done.stderr or done.stdout or "opencode models failed").strip()[:200])
        return sorted({line.strip() for line in done.stdout.splitlines() if line.strip() and " " not in line.strip()})
    raise ValueError(f"{name or 'this provider'} does not list its models - type the model name")


def make_stt_client(cfg: Config):
    from openai import OpenAI

    base_url, key = cfg.resolve_stt()
    return OpenAI(base_url=base_url, api_key=key, timeout=60)
