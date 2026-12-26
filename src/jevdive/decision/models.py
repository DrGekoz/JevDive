# Vendored from trycua/cua, libs/cua-driver/examples/jev-use/python/decision_models.py (MIT).
# Validation semantics are kept byte-for-byte; only imports and unused TypeSafe/S1
# adapters were trimmed for JevDive. See NOTICE for the upstream credit.
"""Closed-candidate decision models for the jev-use example.

Models only select caller-supplied IDs. Candidate construction, capture
freshness, Driver actions, and independent verification stay with the caller.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Literal, Mapping, Protocol

from .request import REQUEST_SCHEMA, REQUEST_SCHEMA_V2, provider_observation


DecisionKind = Literal["selected", "reobserve", "abstain", "error"]


@dataclass(frozen=True)
class DecisionRequest:
    goal: str
    capture_id: str
    regions: tuple[Mapping[str, Any], ...]
    history: tuple[Mapping[str, str], ...]
    candidates: tuple[Mapping[str, str], ...]
    # v2 only (RFC #4268): native snapshot and compact accessibility elements,
    # and task steps counted from the runner's own performed actions (#4313).
    schema: str = REQUEST_SCHEMA
    snapshot_id: str | None = None
    elements: tuple[Mapping[str, str], ...] = ()
    progress: tuple[Mapping[str, Any], ...] = ()
    # Jev with images: the screenshot the runner captured for this step (PNG or JPEG bytes).
    # It is never part of provider_observation(): only an image-capable provider sends it.
    screenshot: bytes | None = None

    @classmethod
    def from_validated(cls, request: Mapping[str, Any]) -> "DecisionRequest":
        return cls(
            goal=request["goal"],
            capture_id=request["capture_id"],
            regions=tuple(request["regions"]),
            history=tuple(request["history"]),
            candidates=tuple(MappingProxyType(dict(item)) for item in request["candidates"]),
            schema=request.get("schema", REQUEST_SCHEMA),
            snapshot_id=request.get("snapshot_id"),
            elements=tuple(MappingProxyType(dict(item)) for item in request.get("elements", ())),
            progress=tuple(MappingProxyType(dict(item)) for item in request.get("progress", ())),
        )

    @property
    def criteria(self) -> dict[str, str]:
        return {item["id"]: item["description"] for item in self.candidates}

    def provider_observation(self) -> dict[str, Any]:
        """The provider observation; byte-identical to v1 for a v1 request."""
        validated: dict[str, Any] = {
            "schema": self.schema,
            "capture_id": self.capture_id,
            "regions": list(self.regions),
            "history": list(self.history),
            "candidates": [dict(item) for item in self.candidates],
        }
        if self.schema == REQUEST_SCHEMA_V2:
            validated["snapshot_id"] = self.snapshot_id
            validated["elements"] = [dict(item) for item in self.elements]
            validated["progress"] = [dict(item) for item in self.progress]
        return provider_observation(validated)


@dataclass(frozen=True)
class ModelScores:
    probabilities: Mapping[str, float]
    model: str
    selected_id: str | None = None
    confidence: float | None = None


@dataclass(frozen=True)
class DecisionResult:
    kind: DecisionKind
    capture_id: str
    selected_id: str | None
    model: str
    confidence: float | None
    probabilities: Mapping[str, float]
    reason: str | None = None
    # Why the call failed, for the bar: the reason code alone ("model_error") tells the user nothing.
    detail: str | None = None

    def to_wire(self) -> dict[str, Any]:
        return {
            "schema": "cua.decision_choice_v1",
            "kind": self.kind,
            "capture_id": self.capture_id,
            "selected_id": self.selected_id,
            "model": self.model,
            "confidence": self.confidence,
            "probabilities": dict(self.probabilities),
            "reason": self.reason,
        }


class DecisionModel(Protocol):
    name: str

    def score(self, request: DecisionRequest) -> ModelScores: ...


def choose(model: DecisionModel, request: DecisionRequest) -> DecisionResult:
    """Reject malformed scores without converting them into an action."""
    try:
        allowed = request.criteria
        scores = model.score(request)
        if not isinstance(scores.model, str) or not 0 < len(scores.model) <= 128:
            raise ValueError("model identity must be a bounded string")
        if set(scores.probabilities) != set(allowed):
            raise ValueError("probability IDs do not match the candidate IDs")
        probabilities = dict(scores.probabilities)
        if any(
            not isinstance(value, (int, float))
            or isinstance(value, bool)
            or not math.isfinite(value)
            or not 0 <= value <= 1
            for value in probabilities.values()
        ):
            raise ValueError("probabilities must be finite numbers in [0, 1]")
        if abs(sum(probabilities.values()) - 1) > 0.02:
            raise ValueError("probability mass must be approximately one")
        top = max(probabilities.values())
        winners = [candidate_id for candidate_id in allowed if probabilities[candidate_id] == top]
        if len(winners) != 1:
            raise ValueError("a tied top score is not actionable")
        selected = winners[0] if scores.selected_id is None else scores.selected_id
        if selected != winners[0]:
            raise ValueError("selection must be an allowed argmax")
        confidence = scores.confidence if scores.confidence is not None else probabilities[selected]
        if (
            not isinstance(confidence, (int, float))
            or isinstance(confidence, bool)
            or not math.isfinite(confidence)
            or not 0 <= confidence <= 1
        ):
            raise ValueError("confidence must be a finite number in [0, 1]")
        kind: DecisionKind = "selected"
        if selected == "reobserve":
            kind = "reobserve"
        elif selected == "abstain":
            kind = "abstain"
        return DecisionResult(
            kind=kind,
            capture_id=request.capture_id,
            selected_id=selected,
            model=scores.model,
            confidence=confidence,
            probabilities=probabilities,
        )
    except Exception as error:
        reason = "option_limit" if isinstance(error, OptionLimitError) else "model_error"
        model_name = getattr(model, "name", "unknown")
        if not isinstance(model_name, str) or not 0 < len(model_name) <= 128:
            model_name = "unknown"
        how = f"{type(error).__name__}: {error}"[:240]
        return DecisionResult("error", request.capture_id, None, model_name, None, {}, reason, how)


class OptionLimitError(ValueError):
    pass


class MockDecisionModel:
    """The deterministic chooser: the first offered action candidate, or reobserve."""

    name = "mock"

    def score(self, request: DecisionRequest) -> ModelScores:
        selected = next(
            (
                item["id"]
                for item in request.candidates
                if item["id"] not in {"reobserve", "abstain"}
            ),
            "reobserve",
        )
        return ModelScores(
            {item["id"]: float(item["id"] == selected) for item in request.candidates},
            self.name,
        )
