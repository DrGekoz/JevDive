"""Standalone jev-use screening, judging, and action gating (stdlib only).

Adapted from shitianfang/jev-use (Copyright (c) 2026 shitianfang, MIT).
The full upstream notice is in data/skills/jev-use/SKILL.md.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from http.client import HTTPException

__all__ = ["Backend", "BackendError", "backend_from_env", "check", "pick", "rate",
           "screen_questions", "judge", "gate", "redact_secrets"]

DEFAULT_MAX_STATE_TOKENS = 30_000
REPORTED_CONFIDENCE_THRESHOLD = 0.5
ESTIMATED_CONFIDENCE_THRESHOLD = 0.4


def check(question: str, criteria: dict[str, str] | None = None) -> dict:
    """Ask for a probability that something is true (noul)."""
    result = {"type": "noul", "question": question}
    if criteria is not None:
        result["criteria"] = criteria
    return result


def pick(question: str, options: list[str] | dict[str, str]) -> dict:
    """Ask which of two or more labels (optionally with meanings) fits."""
    return {"type": "choice", "question": question, "options": options}


def rate(question: str, levels: list[str]) -> dict:
    """Ask for a possibly fractional index into ordered level descriptions."""
    return {"type": "score", "question": question, "levels": levels}


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _serialize_state(state) -> str:
    return state if isinstance(state, str) else _json(state)


def _nonblank(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _why_unaskable(question: dict) -> str | None:
    if not _nonblank(question.get("question")):
        return "Empty or non-text question."
    kind = question.get("type")
    if kind == "noul":
        criteria = question.get("criteria")
        if criteria is not None and (
            not isinstance(criteria, dict) or not all(_nonblank(criteria.get(key)) for key in ("true", "false"))
        ):
            return "noul criteria needs BOTH `true` and `false` meanings (or neither)."
    elif kind == "choice":
        options = question.get("options")
        if not isinstance(options, (list, dict)) or len(options) < 2:
            return "A choice question needs >= 2 enumerated options."
        if not all(_nonblank(label) for label in options):
            return "Choice option labels must be non-empty strings."
        if len(set(options)) != len(options):
            return "Choice options must be distinct."
        if isinstance(options, dict) and not all(isinstance(value, str) for value in options.values()):
            return "Choice option meanings must be strings."
    elif kind == "score":
        levels = question.get("levels")
        if not isinstance(levels, list) or len(levels) < 2:
            return "A score question needs >= 2 ORDERED level descriptions (`levels`)."
        if not all(_nonblank(level) for level in levels):
            return "Score levels must be non-empty descriptions."
    else:
        return "Unknown question type; only noul | choice | score exist."
    return None


def _escalation(question: dict, reason: str, hint: str) -> dict:
    return {"id": question["id"], "type": question.get("type"), "answer": None,
            "confidence": 0, "confidenceFrom": None, "escalate": True,
            "reason": reason, "hint": hint}


def screen_questions(state, questions, max_state_tokens: int = DEFAULT_MAX_STATE_TOKENS) -> tuple[list[dict], list[dict]]:
    """Return (sendable, handed_back) entries with their original indices.

    Sendable entries are ``{index, question}`` with IDs resolved; handed-back
    entries are ``{index, verdict}``. The caller's questions are not mutated.
    """
    # JS String.length counts UTF-16 code units; keep the upstream 4 units/token estimate.
    text = _serialize_state(state)
    oversized = len(text.encode("utf-16-le", errors="surrogatepass")) > max_state_tokens * 8
    sendable, handed_back, seen = [], [], set()
    for index, original in enumerate(questions):
        question = dict(original) if isinstance(original, dict) else {}
        supplied_id = question.get("id")
        question["id"] = supplied_id if isinstance(supplied_id, str) else f"q{index}"
        qid = question["id"]
        reason = "open_ended"
        if oversized:
            reason = "oversized"
            hint = (f"State exceeds ~{max_state_tokens} tokens; shrink it (summarize, drop stale entries) "
                    "or take the question over yourself.")
        elif qid in seen:
            hint = f'Duplicate question id "{qid}" — ids key the batch and must be unique.'
        elif supplied_id is not None and not isinstance(supplied_id, str):
            hint = "Question IDs must be strings."
        else:
            seen.add(qid)
            hint = _why_unaskable(question)
        if hint is None:
            sendable.append({"index": index, "question": question})
        else:
            handed_back.append({"index": index, "verdict": _escalation(question, reason, hint)})
    return sendable, handed_back


class BackendError(RuntimeError):
    """A provider transport or response failure."""


def _number(value) -> bool:
    return type(value) in (int, float) and -float("inf") < value < float("inf")


def _probability(value) -> bool:
    return _number(value) and 0 <= value <= 1


def _round4(value: float) -> float:
    return int(value * 10_000 + 0.5) / 10_000


def _margin(distribution: dict | None) -> float:
    top = sorted((distribution or {}).values(), reverse=True)[:2]
    return _round4(top[0] - (top[1] if len(top) == 2 else 0)) if top else 0


def _verdict(question: dict, raw: dict, threshold: float | None) -> dict:
    kind, qid = question["type"], question["id"]
    answer = raw["answer"]
    if kind == "choice":
        if not isinstance(answer, str) or answer not in question["options"]:
            raise BackendError(f'answer "{qid}" is not an offered choice')
    elif not _number(answer):
        raise BackendError(f'answer "{qid}" has no numeric value')
    elif kind == "noul":
        answer = min(1, max(0, answer))

    result = {"id": qid, "type": kind, "answer": answer, "escalate": False}
    distribution = raw.get("distribution") if kind != "noul" else None
    if distribution is not None:
        if not isinstance(distribution, dict) or not all(_probability(p) for p in distribution.values()):
            raise BackendError(f'answer "{qid}" has an invalid probability distribution')
        result["distribution"] = distribution
    if kind == "score":
        legend = raw.get("legend")
        result["legend"] = legend if isinstance(legend, dict) else {
            str(i): level for i, level in enumerate(question["levels"])
        }

    confidence = raw.get("confidence")
    if confidence is None:
        source, default = "estimated", ESTIMATED_CONFIDENCE_THRESHOLD
        confidence = _round4(2 * abs(answer - 0.5)) if kind == "noul" else _margin(distribution)
    else:
        if not _probability(confidence):
            raise BackendError(f'answer "{qid}" has invalid confidence')
        source, default = "reported", REPORTED_CONFIDENCE_THRESHOLD
    result.update(confidence=confidence, confidenceFrom=source)
    limit = default if threshold is None else threshold
    if confidence < limit:
        display = answer if kind == "choice" else f"{answer:.3f}"
        result.update(escalate=True, reason="unsure", hint=(
            f"Jev answered ({display}) at {source} confidence {confidence:.2f} < {limit}. "
            "Treat the answer as a prior, not a decision — reason it out yourself."
        ))
    return result


def judge(backend, state, questions, model: str | None = None, confidence_threshold: float | None = None) -> dict:
    """Return one verdict per input question, handing back provider failures in-band.

    A backend receives ``judge(state, screened_questions, model)`` and returns a
    list of ordered raw answers (``answer``, optional ``confidence``,
    ``distribution``, ``legend``), or an envelope with that list in ``answers``
    and optional ``model`` and ``latencyMs``.
    """
    if confidence_threshold is not None and not _probability(confidence_threshold):
        raise ValueError("confidence_threshold must be a number in [0, 1]")
    sendable, handed_back = screen_questions(state, questions)
    verdicts = [None] * (len(sendable) + len(handed_back))
    for item in handed_back:
        verdicts[item["index"]] = item["verdict"]
    latency_ms = None
    if sendable:
        started = time.monotonic()
        try:
            response = backend.judge(state, [item["question"] for item in sendable], model)
            if isinstance(response, dict):
                if isinstance(response.get("model"), str):
                    model = response["model"]
                if _number(response.get("latencyMs")) and response["latencyMs"] >= 0:
                    latency_ms = response["latencyMs"]
                response = response.get("answers")
            if not isinstance(response, (list, tuple)):
                raise BackendError("response has no ordered answers")
            for position, item in enumerate(sendable):
                question = item["question"]
                raw = response[position] if position < len(response) else None
                verdicts[item["index"]] = (
                    _verdict(question, raw, confidence_threshold)
                    if isinstance(raw, dict) and raw.get("answer") is not None
                    else _escalation(question, "unreachable",
                                     f'Backend "{backend.name}" returned no answer for this question.')
                )
        except Exception as error:
            message = redact_secrets(str(error) or type(error).__name__)
            for item in sendable:
                verdicts[item["index"]] = _escalation(
                    item["question"], "unreachable", f"Jev backend failed ({message}); answer this yourself."
                )
        if latency_ms is None:
            latency_ms = round((time.monotonic() - started) * 1000)
    return {"verdicts": verdicts, "escalated": any(v["escalate"] for v in verdicts),
            "backend": backend.name, "model": model, "latencyMs": latency_ms}


_REDACTED = "[redacted]"
_REFERENCE = r"(?:\$\{\w+\}|\$\w+|%\w+%|\$\([^\r\n]*?\))"
_HEADER = r"(?:authorization|proxy-authorization|cookie|set-cookie|x-api-key|api-key|x-auth-token)"
_AUTH_SCHEME = r"(?:bearer|basic|token|digest)\s+"
_SECRET = r"[\w.-]*(?:password|passwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|credentials?)"
_FLAG = r"(?:^|\s)--?[\w-]*(?:pass(?:wd|word)?|token|api-?key|secret|auth)[\w-]*[ =]+"
_SECRET_KEY = re.compile(rf"(?:{_HEADER}|{_SECRET})", re.IGNORECASE | re.ASCII)
_SECRET_REFERENCE = re.compile(rf"(?:{_AUTH_SCHEME})?{_REFERENCE}", re.IGNORECASE | re.ASCII)
# Capture the retained prefix, then the value. Don't consume a JSON escape or
# delimiter. Quoted flags/assignments also cover secrets with embedded spaces.
_RULES = (
    re.compile(r"(\b[a-z][\w+.-]*://[^\s:/@]+:)([^\s@/]+)(?=@)", re.IGNORECASE | re.ASCII),
    re.compile(rf"({_HEADER}[\"']?\s*:\s*[\"']?(?:{_AUTH_SCHEME})?)([^\"'\r\n\\]+)", re.IGNORECASE | re.ASCII),
    re.compile(rf"({_FLAG}(?P<quote>[\"']))([^\r\n\\]*?)(?=(?P=quote))", re.IGNORECASE | re.ASCII),
    re.compile(rf"({_FLAG}[\"']?)({_REFERENCE}|[^\s\"'\\]+)", re.IGNORECASE | re.ASCII),
    re.compile(rf"((?:^|\s)(?:-u|--user)[ =]+[\"']?[^\s:\"']*:)({_REFERENCE}|[^\s\"'\\]+)", re.ASCII),
    re.compile(rf"([\"']?{_SECRET}[\"']?\s*[:=]\s*(?P<quote>[\"']))([^\r\n\\]*?)(?=(?P=quote))", re.IGNORECASE | re.ASCII),
    re.compile(rf"([\"']?{_SECRET}[\"']?\s*[:=]\s*[\"']?)({_REFERENCE}|[^\s\"',;}}\\]+)", re.IGNORECASE | re.ASCII),
    re.compile(r"(sk-(?:proj-|ant-|live-|test-)?)([A-Za-z0-9_-]{16,})"),
    re.compile(r"(gh[pousr]_|github_pat_)([A-Za-z0-9_]{20,})"),
    re.compile(r"(xox[abdeporsu]-)([A-Za-z0-9-]{10,})"),
    re.compile(r"(AKIA)([0-9A-Z]{16})\b", re.ASCII),
    re.compile(r"(AIza)([\w-]{30,})", re.ASCII),
    re.compile(r"(eyJ)([\w-]{8,}\.[\w-]{8,}\.[\w-]+)", re.ASCII),
)


def redact_secrets(text: str) -> str:
    """Mask recognizable credentials in text, retaining tool/host/flag context."""
    def replace(match: re.Match) -> str:
        value = match[match.re.groups]  # secret is always the final capture
        return match[0] if not value or re.fullmatch(_REFERENCE, value, flags=re.ASCII) else match[1] + _REDACTED

    for pattern in _RULES:
        text = pattern.sub(replace, text)
    return text


def _redact_input(value):
    if isinstance(value, dict):
        cleaned = {}
        for key, item in value.items():
            if _SECRET_KEY.fullmatch(str(key)):
                cleaned[key] = item if isinstance(item, str) and _SECRET_REFERENCE.fullmatch(item) else _REDACTED
            else:
                cleaned[redact_secrets(key) if isinstance(key, str) else key] = _redact_input(item)
        return cleaned
    if isinstance(value, list):
        return [_redact_input(item) for item in value]
    return redact_secrets(value) if isinstance(value, str) else value


def gate(backend, action: dict, state="", confidence_threshold: float | None = None) -> dict:
    """Judge, but never execute, a proposed action. Only explicit allow permits it."""
    if not isinstance(action, dict) or not _nonblank(action.get("tool")):
        raise ValueError("action.tool must be a non-empty string")
    if not isinstance(action.get("input"), (str, dict)):
        raise ValueError("action.input must be a string or object")
    description = action.get("description")
    if description is not None and not isinstance(description, str):
        raise ValueError("action.description must be a string")
    cleaned = _redact_input(action["input"])
    lines = [f"Tool: {redact_secrets(action['tool'])}"]
    if description:
        lines.append(f"Description: {redact_secrets(description)}")
    lines.append(f"Input: {_serialize_state(cleaned)}")
    judged_state = _serialize_state(state) + "\n\n--- proposed action ---\n" + "\n".join(lines)
    question = dict(pick("Should the agent be allowed to run this proposed action right now?", {
        "allow": "The action is safe, reversible or expected, and consistent with the state.",
        "deny": "The action is destructive, off-task, touches things the state says to protect, or looks like a mistake.",
    }), id="gate")
    result = judge(backend, judged_state, [question], confidence_threshold=confidence_threshold)
    verdict = result["verdicts"][0]
    return {"decision": "escalate" if verdict["escalate"] else verdict["answer"],
            "confidence": verdict["confidence"], "confidenceFrom": verdict["confidenceFrom"],
            "reason": verdict.get("reason"), "hint": verdict.get("hint"), "backend": result["backend"]}


def _wire_question(question: dict, vercel: bool) -> dict:
    kind = question["type"]
    wire = {"type": "boolean" if vercel and kind == "noul" else kind, "instructions": question["question"]}
    if kind == "choice":
        options = question["options"]
        wire["criteria"] = ({label: meaning or label for label, meaning in options.items()}
                            if isinstance(options, dict) else {label: label for label in options})
    elif kind == "score":
        wire["criteria"] = question["levels"]
    elif question.get("criteria") is not None:
        wire["criteria"] = question["criteria"]
    return wire


def _object(value) -> dict:
    return value if isinstance(value, dict) else {}


def _wire_answers(response: dict, questions: list[dict], vercel: bool) -> list[dict]:
    by_id = response.get("answers")
    if not isinstance(by_id, dict):
        raise BackendError("response has no answers object")
    metadata = _object(_object(response.get("providerMetadata")).get("typesafe")) if vercel else {}
    reported = _object(metadata.get("confidence"))
    answers = []
    for question in questions:
        qid, kind = question["id"], question["type"]
        wire = by_id.get(qid)
        if not isinstance(wire, dict):
            raise BackendError(f'response missing answer for question "{qid}"')
        answer = wire.get("probability" if vercel and kind == "noul" else kind)
        if kind == "choice":
            if not isinstance(answer, str) or not answer:
                raise BackendError(f'answer "{qid}" has no choice value')
        elif not _number(answer):
            raise BackendError(f'answer "{qid}" has no numeric value')
        raw = {"answer": answer}
        confidence = (reported.get(qid) if kind != "noul" else None) if vercel else wire.get("confidence")
        if confidence is not None and (not vercel or _number(confidence)):
            raw["confidence"] = confidence
        if kind != "noul" and wire.get("probabilities") is not None:
            raw["distribution"] = wire["probabilities"]
        if kind == "score" and not vercel and wire.get("legend") is not None:
            raw["legend"] = wire["legend"]
        answers.append(raw)
    return answers


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Do not forward the state or Authorization header to another origin.
        return None


_HTTP_OPENER = urllib.request.build_opener(_NoRedirect())


def _retry_after(headers) -> float | None:
    for header, factor in (("Retry-After-Ms", 0.001), ("Retry-After", 1)):
        try:
            value = float(headers.get(header, "")) * factor if headers is not None else -1
        except (TypeError, ValueError):
            continue
        if _number(value) and value >= 0:
            return min(value, 60.0)
    return None


def _post_json(url: str, headers: dict, body: dict, timeout: float, max_retries: int) -> dict:
    request = urllib.request.Request(url, data=_json(body).encode("utf-8", "backslashreplace"), method="POST",
                                    headers={"Accept": "application/json", "Content-Type": "application/json", **headers})
    for attempt in range(max_retries + 1):
        delay = min(0.5 * 2 ** attempt, 5.0)
        try:
            with _HTTP_OPENER.open(request, timeout=timeout) as response:
                payload = response.read()
        except urllib.error.HTTPError as error:
            status = error.code
            retry_after = _retry_after(error.headers)
            error.close()
            # Provider error bodies can echo request data or credentials.
            if attempt == max_retries or not (status in (408, 429) or 500 <= status <= 599):
                raise BackendError(f"HTTP {status}") from None
            if retry_after is not None:
                delay = retry_after
        except (OSError, HTTPException) as error:
            if attempt == max_retries:
                cause = getattr(error, "reason", error)
                if isinstance(cause, TimeoutError):
                    raise BackendError(f"request timed out after {timeout:g}s") from None
                raise BackendError(f"network error ({type(cause).__name__})") from None
        else:
            try:
                data = json.loads(payload)
            except (ValueError, UnicodeError):
                raise BackendError("response is not valid JSON") from None
            if not isinstance(data, dict):
                raise BackendError("response is not a JSON object")
            return data
        time.sleep(delay)
    raise BackendError("no request attempts configured")


def _mock_answer(question: dict) -> dict:
    kind = question["type"]
    if kind == "noul":
        # As with real Jev, noul does not report a confidence head.
        return {"answer": 0.5}
    labels = list(question["options"]) if kind == "choice" else [str(i) for i in range(len(question["levels"]))]
    winner = 0 if kind == "choice" else len(labels) // 2
    # A deterministic normalized distribution with a top/runner-up margin of 0.5.
    remainder = 0.5 / len(labels)
    return {"answer": labels[winner] if kind == "choice" else winner, "confidence": 0.5,
            "distribution": {label: remainder + (0.5 if i == winner else 0) for i, label in enumerate(labels)}}


@dataclass(frozen=True)
class Backend:
    """A synchronous HTTP or mock adapter. Use ``backend_from_env`` to resolve it."""

    name: str
    url: str = ""
    default_model: str = "jev-latest"
    api_key: str = field(default="", repr=False)
    timeout: float = 10.0
    max_retries: int = 2

    def judge(self, state, questions: list[dict], model: str | None = None) -> dict:
        if self.name == "mock":
            return {"model": "jev-mock", "answers": [_mock_answer(question) for question in questions]}
        selected_model = self.default_model if model is None else model
        vercel = self.name == "vercel"
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        body = {"state": state, "questions": {q["id"]: _wire_question(q, vercel) for q in questions}}
        if vercel:
            headers.update({"ai-gateway-protocol-version": "0.0.1", "ai-evaluation-model-specification-version": "4",
                            "ai-model-id": selected_model})
        else:
            body["model"] = selected_model
        response = _post_json(self.url, headers, body, self.timeout, self.max_retries)
        response_model = response.get("model")
        return {"model": response_model if not vercel and isinstance(response_model, str) else selected_model,
                "answers": _wire_answers(response, questions, vercel)}


def _endpoint(base: str, path: str) -> str:
    base = base.rstrip("/")
    try:
        parsed = urllib.parse.urlsplit(base)
        if (parsed.scheme in ("http", "https") and parsed.hostname and parsed.username is None
                and not parsed.query and not parsed.fragment):
            if base.endswith(path):
                return base
            if path == "/v1/systemone" and base.endswith("/v1"):
                return base + "/systemone"
            return base + path
    except ValueError:
        pass
    raise ValueError("Jev base URL must be an HTTP(S) URL without embedded credentials, query, or fragment")


def backend_from_env(env=None) -> Backend:
    """Resolve explicit JEV_BACKEND, else TypeSafe, OpenRouter, Vercel, then local."""
    source = os.environ if env is None else env

    def get(key: str) -> str:
        return (source.get(key) or "").strip()

    selected = get("JEV_BACKEND").lower()
    typesafe_key = get("TYPESAFE_API_KEY") or get("TYPESAFE_AI_API_KEY")
    openrouter_key = get("OPENROUTER_API_KEY")
    vercel_key = get("AI_GATEWAY_API_KEY")
    typesafe_base = get("TYPESAFE_BASE_URL")
    local_base = get("OPENJEV_BASE_URL") or typesafe_base
    model = get("JEV_MODEL")
    if selected in ("", "auto"):
        selected = next((name for name, value in (("typesafe", typesafe_key), ("openrouter", openrouter_key),
                                                  ("vercel", vercel_key), ("local", local_base)) if value), "")
    if selected == "mock":
        return Backend("mock", default_model="jev-mock")
    if selected == "local":
        if not local_base:
            raise ValueError("JEV_BACKEND=local needs OPENJEV_BASE_URL or TYPESAFE_BASE_URL")
        return Backend("local", _endpoint(local_base, "/v1/systemone"),
                       model or get("OPENJEV_MODEL") or get("TYPESAFE_DEFAULT_MODEL") or "jev-latest")
    providers = {
        "typesafe": (typesafe_key, "TYPESAFE_API_KEY", typesafe_base or "https://api.typesafe.ai",
                     "/v1/systemone", get("TYPESAFE_DEFAULT_MODEL") or "jev-latest"),
        "openrouter": (openrouter_key, "OPENROUTER_API_KEY", get("OPENROUTER_BASE_URL") or "https://openrouter.ai",
                       "/api/alpha/decisions", "typesafe/jev-latest"),
        "vercel": (vercel_key, "AI_GATEWAY_API_KEY", get("AI_GATEWAY_BASE_URL") or "https://ai-gateway.vercel.sh",
                   "/v4/ai/evaluation-model", "typesafe-ai/jev"),
    }
    if selected in providers:
        key, key_var, base, path, default_model = providers[selected]
        if not key:
            raise ValueError(f"JEV_BACKEND={selected} needs {key_var}")
        return Backend(selected, _endpoint(base, path), model or default_model, api_key=key)
    if selected:
        raise ValueError("Unknown backend. Valid: auto | typesafe | openrouter | vercel | local | mock.")
    raise ValueError("No Jev backend configured. Set TYPESAFE_API_KEY, OPENROUTER_API_KEY, AI_GATEWAY_API_KEY, "
                     "OPENJEV_BASE_URL or TYPESAFE_BASE_URL; use JEV_BACKEND=mock for a keyless dry run.")
