"""Backend selection and stdlib transports for Jev's three wire dialects."""

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from time import monotonic
from typing import Protocol, TypedDict
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .protocol import Question, State, option_entries, serialize_state

TYPESAFE_BASE_URL = "https://api.typesafe.ai"
TYPESAFE_DEFAULT_MODEL = "jev-latest"
OPENROUTER_URL = "https://openrouter.ai/api/alpha/decisions"
OPENROUTER_DEFAULT_MODEL = "typesafe/jev-latest"
VERCEL_URL = "https://ai-gateway.vercel.sh/v4/ai/evaluation-model"
VERCEL_DEFAULT_MODEL = "typesafe-ai/jev"
DEFAULT_TIMEOUT = 10.0
_MAX_RESPONSE_BYTES = 4 * 1024 * 1024


class RawAnswer(TypedDict, total=False):
    answer: str | int | float
    confidence: float
    distribution: dict[str, float]
    legend: dict[str, str]


class BackendResponse(TypedDict, total=False):
    answers: list[RawAnswer | None]
    model: str
    latencyMs: int


class Backend(Protocol):
    name: str
    default_model: str | None

    def judge(self, state: State, questions: list[Question],
              model: str | None = None) -> BackendResponse: ...


class BackendError(RuntimeError):
    """A provider or transport failure. Use only safe text in the message."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Don't follow redirects with a bearer token or judged state.
        return None


def _post_json(url: str, headers: dict[str, str], body: dict, timeout: float) -> dict:
    try:
        parsed = urlsplit(url)
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or parsed.query or parsed.fragment):
            raise BackendError("Invalid Jev backend URL.")
        request = Request(url, method="POST",
                          headers={"Content-Type": "application/json", "Accept": "application/json", **headers},
                          data=json.dumps(body, separators=(",", ":"), allow_nan=False).encode("utf-8"))
        with build_opener(_NoRedirect()).open(request, timeout=timeout) as response:
            raw = response.read(_MAX_RESPONSE_BYTES + 1)
        if len(raw) > _MAX_RESPONSE_BYTES:
            raise BackendError("Jev response exceeds the size limit.")
        result = json.loads(raw)
    except HTTPError as exc:
        exc.close()
        raise BackendError(f"Jev returned HTTP {exc.code}.") from None
    except (URLError, OSError):
        raise BackendError("Jev connection failed or timed out.") from None
    except ValueError:
        raise BackendError("Invalid Jev request or response JSON.") from None
    if not isinstance(result, dict):
        raise BackendError("Jev response is not a JSON object.")
    return result


def _wire_questions(questions: list[Question], *, vercel: bool) -> dict:
    wire: dict = {}
    for question in questions:
        kind = question["type"]
        item = {"type": "boolean" if vercel and kind == "noul" else kind,
                "instructions": question["question"]}
        if kind == "choice":
            item["criteria"] = {label: meaning or label for label, meaning in option_entries(question["options"])}
        elif kind == "score":
            item["criteria"] = question["levels"]
        elif question.get("criteria") is not None:
            item["criteria"] = {key: question["criteria"][key] for key in ("true", "false")}
        wire[question["id"]] = item
    return wire


def _mapping(value) -> dict:
    return value if isinstance(value, dict) else {}


def _answers(response: dict, questions: list[Question], *, vercel: bool) -> list[RawAnswer | None]:
    by_id = response.get("answers")
    if not isinstance(by_id, dict):
        raise BackendError("Jev response has no answers object.")
    reported = _mapping(_mapping(_mapping(response.get("providerMetadata")).get("typesafe")).get("confidence"))
    answers: list[RawAnswer | None] = []
    for question in questions:
        ident, kind = question["id"], question["type"]
        row = by_id.get(ident)
        boolean = vercel and kind == "noul"
        expected_type = "boolean" if boolean else kind
        if isinstance(row, dict) and row.get("type", expected_type) == expected_type:
            raw = {"answer": row.get("probability" if boolean else kind)}
            confidence = (None if boolean else reported.get(ident)) if vercel else row.get("confidence")
            if confidence is not None:
                raw["confidence"] = confidence
            if kind != "noul" and row.get("probabilities") is not None:
                raw["distribution"] = row["probabilities"]
            if kind == "score" and not vercel and row.get("legend") is not None:
                raw["legend"] = row["legend"]
            answers.append(raw)
        else:
            answers.append(None)
    return answers


@dataclass(frozen=True)
class HTTPBackend:
    name: str
    url: str
    default_model: str
    api_key: str = field(repr=False)
    timeout: float = DEFAULT_TIMEOUT

    def judge(self, state: State, questions: list[Question],
              model: str | None = None) -> BackendResponse:
        selected_model = model or self.default_model
        vercel = self.name == "vercel"
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        body = {"state": state, "questions": _wire_questions(questions, vercel=vercel)}
        if vercel:
            headers.update({"ai-gateway-protocol-version": "0.0.1",
                            "ai-evaluation-model-specification-version": "4",
                            "ai-model-id": selected_model})
        else:
            body["model"] = selected_model
        started = monotonic()
        response = _post_json(self.url, headers, body, self.timeout)
        returned_model = response.get("model") if not vercel else None
        return {"answers": _answers(response, questions, vercel=vercel),
                "model": returned_model if isinstance(returned_model, str) and returned_model else selected_model,
                "latencyMs": round((monotonic() - started) * 1000)}


class UnconfiguredBackend:
    name = "unconfigured"
    default_model = None

    def judge(self, state: State, questions: list[Question],
              model: str | None = None) -> BackendResponse:
        raise BackendError("No Jev backend configured. Set a provider key, a local base URL, or JEV_BACKEND=mock.")


def _stable_seed(text: str) -> int:
    # Upstream mock's FNV-1a over UTF-16 code units; for reproducibility, not security.
    data = text.encode("utf-16-le", errors="surrogatepass")
    value = 2166136261
    for index in range(0, len(data), 2):
        value = ((value ^ (data[index] | data[index + 1] << 8)) * 16777619) & 0xFFFFFFFF
    return value


class MockBackend:
    name = "mock"
    default_model = "jev-mock"

    def __init__(self, script: Mapping[str, RawAnswer] | None = None):
        self._script = dict(script or {})

    def judge(self, state: State, questions: list[Question],
              model: str | None = None) -> BackendResponse:
        text = serialize_state(state)
        answers: list[RawAnswer | None] = []
        for index, question in enumerate(questions):
            ident = question["id"]
            if ident in self._script:
                answers.append(self._script[ident])
                continue
            seed = _stable_seed(f"{text}|{question['question']}|{index}")
            if question["type"] == "noul":
                answers.append({"answer": round((seed % 1000) / 1000 * 0.98 + 0.01, 3)})
            elif question["type"] == "choice":
                labels = [label for label, _ in option_entries(question["options"])]
                winner = labels[seed % len(labels)]
                answers.append({"answer": winner, "confidence": 0.85,
                                "distribution": _mock_distribution(labels, winner)})
            else:
                labels = [str(i) for i in range(len(question["levels"]))]
                winner = seed % len(labels)
                answers.append({"answer": winner, "confidence": 0.8,
                                "distribution": _mock_distribution(labels, str(winner))})
        return {"answers": answers, "model": self.default_model}


def _mock_distribution(labels: list[str], winner: str) -> dict[str, float]:
    return {label: 0.85 if label == winner else round(0.15 / (len(labels) - 1), 3)
            for label in labels}


def _systemone_url(base: str) -> str:
    root = base.rstrip("/")
    if root.endswith("/v1/systemone"):
        return root
    return root + ("/systemone" if root.endswith("/v1") else "/v1/systemone")


def create_backend(env: Mapping[str, str] | None = None, *, timeout: float = DEFAULT_TIMEOUT) -> Backend:
    """Resolve the documented priority on every tool invocation, without probing."""
    source = os.environ if env is None else env

    def setting(name: str) -> str:
        return source.get(name, "").strip()

    if setting("JEV_BACKEND").lower() == "mock":
        return MockBackend()
    model = setting("JEV_MODEL")
    typesafe_base = setting("TYPESAFE_BASE_URL")
    if key := setting("TYPESAFE_API_KEY"):
        return HTTPBackend("typesafe", _systemone_url(typesafe_base or TYPESAFE_BASE_URL),
                           model or TYPESAFE_DEFAULT_MODEL, key, timeout)
    if key := setting("OPENROUTER_API_KEY"):
        return HTTPBackend("openrouter", OPENROUTER_URL, model or OPENROUTER_DEFAULT_MODEL, key, timeout)
    if key := setting("AI_GATEWAY_API_KEY"):
        return HTTPBackend("vercel", VERCEL_URL, model or VERCEL_DEFAULT_MODEL, key, timeout)
    if base := (typesafe_base or setting("OPENJEV_BASE_URL")):
        return HTTPBackend("local", _systemone_url(base), model or TYPESAFE_DEFAULT_MODEL, "", timeout)
    return UnconfiguredBackend()
