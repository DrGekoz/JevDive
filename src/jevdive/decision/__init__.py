"""The closed-candidate decision boundary, vendored from the cua jev-use example.

A decision model only ever picks one ID from a table the caller built. The
caller (DecisionRunner) observes through cua-driver, builds the table, sends a
validated ``cua.jev_choice_request_v1|v2``, validates the answer, gates risky
candidates, dispatches at most one driver action and verifies the result from a
fresh observation.
"""

from .driver import Driver, DriverError, driver_binary
from .models import (
    DecisionKind,
    DecisionModel,
    DecisionRequest,
    DecisionResult,
    MockDecisionModel,
    ModelScores,
    choose,
)
from .openjev import OpenJevConfig, OpenJevDecisionModel, OpenJevError, read_openjev_config
from .drex import DrexConfig, DrexDecisionModel, read_drex_config
from .typesafe import TypeSafeDecisionModel
from .fallback import FallbackChain, Switch, classify
from .providers import PROVIDERS, build_decision_model, build_provider, provider_names
from .runner import Candidate, DecisionRunner, RunResult
from .request import validate_request

__all__ = [
    "Candidate",
    "DrexConfig",
    "DrexDecisionModel",
    "FallbackChain",
    "PROVIDERS",
    "Switch",
    "TypeSafeDecisionModel",
    "build_decision_model",
    "build_provider",
    "classify",
    "provider_names",
    "read_drex_config",
    "DecisionKind",
    "DecisionModel",
    "DecisionRequest",
    "DecisionResult",
    "DecisionRunner",
    "Driver",
    "DriverError",
    "MockDecisionModel",
    "ModelScores",
    "OpenJevConfig",
    "OpenJevDecisionModel",
    "OpenJevError",
    "RunResult",
    "choose",
    "driver_binary",
    "read_openjev_config",
    "validate_request",
]
