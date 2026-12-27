"""TypeSafe Jev adapter for the DecisionModel seam.

Uses the official ``typesafe_sdk`` client when it is installed: the System One
call sends the provider observation as ``state.observation`` (the same text the
Drex adapter sends) and one closed ``choice`` question with the goal and the
caller-supplied candidate criteria. The SDK reads its own credentials
(``TYPESAFE_API_KEY`` or its sign-in); a client can also be injected, which is
what the tests do.
"""

from __future__ import annotations

import json
import math
from typing import Any, Mapping

from .models import DecisionRequest, ModelScores
from .openjev import OpenJevError

DEFAULT_MODEL = "jev"


class TypeSafeDecisionModel:
    """DecisionModel backed by TypeSafe's Jev System One API."""

    name = "typesafe"

    def __init__(self, client: Any = None, *, model: str = DEFAULT_MODEL) -> None:
        self._client = client
        self._owned = False
        self.model = model

    def _connect(self) -> Any:
        if self._client is None:
            try:
                from typesafe_sdk import TypeSafeClient
            except ImportError as error:  # not installed: a setup failure, so the chain moves on
                raise OpenJevError("missing_base_url", "the TypeSafe SDK is not installed (pip install typesafe_sdk)") from error
            try:
                client = _client_from_stored_key()
                self._client = client.__enter__() if hasattr(client, "__enter__") else client
                self._owned = True
            except Exception as error:
                raise OpenJevError("missing_base_url", f"the TypeSafe client could not start: {error}") from error
        return self._client

    def close(self) -> None:
        client, self._client = self._client, None
        if client is not None and self._owned and hasattr(client, "__exit__"):
            try:
                client.__exit__(None, None, None)
            except Exception:
                pass
        self._owned = False

    def score(self, request: DecisionRequest) -> ModelScores:
        try:
            from typesafe_sdk import Choice
        except ImportError as error:
            raise OpenJevError("missing_base_url", "the TypeSafe SDK is not installed (pip install typesafe_sdk)") from error
        client = self._connect()
        state: dict[str, Any] = {
            "observation": json.dumps(request.provider_observation(), separators=(",", ":"), ensure_ascii=False)
        }
        extra: dict[str, Any] = {}
        image = getattr(request, "screenshot", None)
        if image:  # Jev with images (experimental): the screen as `screen` in the state
            try:
                from typesafe_sdk import Image
            except ImportError as error:
                raise OpenJevError("missing_base_url", "the TypeSafe SDK has no Image support: update typesafe_sdk") from error
            try:  # the provider refuses any edge outside 280..1568
                from .screen_image import fit

                shot = fit(image)
            except Exception:  # an unreadable capture goes as it came; the provider decides
                shot = image
            state["screen"] = Image(shot)
            extra["extra_headers"] = {"TypeSafe-Danger-Zone-Images": "true"}
        question = {"candidate": Choice(instructions=request.goal, criteria=request.criteria)}
        try:
            response = client.system_one(state=state, questions=question, **extra)
        except OpenJevError:
            raise
        except Exception as error:
            if not image:
                raise OpenJevError("http_error", f"TypeSafe request failed: {error}") from error
            # Jev with images: a screen the provider will not take must not lose the whole task -
            # the same request goes again as text alone.
            plain = {key: value for key, value in state.items() if key != "screen"}
            try:
                response = client.system_one(state=plain, questions=question)
            except OpenJevError:
                raise
            except Exception as retry_error:
                raise OpenJevError("http_error", f"TypeSafe request failed: {retry_error}") from retry_error
        choices = getattr(response, "choices", None)
        if not isinstance(choices, Mapping) or "candidate" not in choices:
            raise OpenJevError("invalid_response", "TypeSafe response has no candidate choice")
        answer = choices["candidate"]
        selected = getattr(answer, "choice", None)
        if not isinstance(selected, str):
            raise OpenJevError("invalid_response", "TypeSafe choice is not a string")
        confidence = getattr(answer, "confidence", None)
        if not _finite_unit(confidence):
            raise OpenJevError("invalid_response", "TypeSafe confidence is invalid")
        raw_probabilities = getattr(answer, "probabilities", None)
        if not isinstance(raw_probabilities, Mapping):
            raise OpenJevError("invalid_response", "TypeSafe probabilities are missing")
        probabilities: dict[str, float] = {}
        for candidate_id, value in raw_probabilities.items():
            if not _finite_unit(value):
                raise OpenJevError("invalid_response", "TypeSafe returned an invalid probability")
            probabilities[str(candidate_id)] = float(value)
        model_value = getattr(response, "model", None)
        model = model_value if isinstance(model_value, str) and model_value.strip() else self.model
        return ModelScores(probabilities, model, selected_id=selected, confidence=float(confidence))


def _client_from_stored_key() -> Any:
    """A TypeSafe client on the key saved in the credential store, else the SDK's own defaults.

    The key set in Settings (Decision Model -> Jev -> key) lives in the OS keychain; the SDK
    only reads TYPESAFE_API_KEY from the environment, so it is handed in explicitly here. An
    explicit key also wins over a placeholder environment value.
    """
    from typesafe_sdk import TypeSafeClient

    try:
        from jevdive import secrets

        stored = (secrets.get_key("typesafe") or "").strip()
    except Exception:
        stored = ""
    return TypeSafeClient(api_key=stored) if stored else TypeSafeClient()


def _finite_unit(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
        and 0 <= float(value) <= 1
    )
