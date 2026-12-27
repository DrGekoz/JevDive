"""Fail-closed approval of an offered candidate immediately before dispatch."""

from __future__ import annotations

from typing import TYPE_CHECKING, Sequence

from .native import RISK_CATEGORIES

if TYPE_CHECKING:
    from .runner import Candidate


class GuardRejected(RuntimeError):
    """The candidate is missing, ambiguous, consumed or not authorized."""


class ActionGuard:
    """Resolve exact IDs, enforce risk policy and prevent replay for an observation.

    Unknown risk tags are blocked by default. ``allow_unknown_risk`` permits
    unrecognized tags, but known risks still need an allowlist or confirmation.
    """

    def __init__(self, *, allowed_risk: frozenset[str] = frozenset(), allow_unknown_risk: bool = False) -> None:
        self.allowed_risk = frozenset(allowed_risk)
        self.allow_unknown_risk = allow_unknown_risk
        self._consumed: set[tuple[str, str]] = set()

    def approve(
        self,
        observation_id: str,
        candidate_id: str,
        candidates: Sequence[Candidate],
        *,
        confirmed: bool = False,
    ) -> Candidate:
        """Return the original offered row without consuming it yet."""
        matches = [candidate for candidate in candidates if candidate.id == candidate_id]
        if len(matches) != 1:
            raise GuardRejected("selection must identify exactly one offered candidate")
        if (observation_id, candidate_id) in self._consumed:
            raise GuardRejected("candidate already consumed for this observation")
        candidate = matches[0]
        if confirmed is not True:
            blocked = candidate.risk - self.allowed_risk
            if self.allow_unknown_risk:
                blocked = blocked.intersection(RISK_CATEGORIES)
            if blocked:
                raise GuardRejected(f"candidate risk requires confirmation: {', '.join(sorted(blocked))}")
        return candidate

    def consume(self, observation_id: str, candidate_id: str) -> None:
        """Mark an approved candidate spent before attempting its action."""
        key = (observation_id, candidate_id)
        if key in self._consumed:
            raise GuardRejected("candidate already consumed for this observation")
        self._consumed.add(key)

    def reset(self) -> None:
        """Forget consumed candidates when starting a new run."""
        self._consumed.clear()
