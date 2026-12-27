"""Hermes registration and the optional, advisory shell pre-call gate."""

import json
import logging
import re
import shlex
from pathlib import Path
from threading import BoundedSemaphore, Thread

from .jevuse.backends import create_backend
from .jevuse.dispatch import is_probability
from .jevuse.gate import gate
from .jevuse.judge import judge

logger = logging.getLogger(__name__)
_TOOLSET = "jev-use"

_STATE = {"type": ["string", "object"], "description": "Facts shared by the questions."}
_THRESHOLD = {"type": "number", "minimum": 0, "maximum": 1,
              "description": "Override the confidence threshold across all confidence sources."}
_STRING_ARRAY = {"type": "array", "items": {"type": "string"}}
_INPUT = {"type": ["string", "object"]}

JUDGE_SCHEMA = {
    "name": "jev_judge",
    "description": "Batch bounded judgments about one state. Take back verdicts marked escalate.",
    "parameters": {
        "type": "object",
        "properties": {
            "state": _STATE,
            "questions": {"type": "array", "items": {
                "type": "object", "properties": {
                    "id": {"type": "string"},
                    "type": {"type": "string", "enum": ["noul", "choice", "score"]},
                    "question": {"type": "string"},
                    "options": {"anyOf": [_STRING_ARRAY, {"type": "object",
                                "additionalProperties": {"type": "string"}}]},
                    "levels": _STRING_ARRAY,
                    "criteria": {"type": "object", "properties": {
                        "true": {"type": "string"}, "false": {"type": "string"},
                    }, "required": ["true", "false"], "additionalProperties": False},
                }, "required": ["type", "question"], "additionalProperties": False,
            }},
            "model": {"type": "string", "minLength": 1},
            "confidence_threshold": _THRESHOLD,
        },
        "required": ["state", "questions"], "additionalProperties": False,
    },
}

GATE_SCHEMA = {
    "name": "jev_gate",
    "description": "Review one proposed action. Returns allow, deny, or escalate; never executes it.",
    "parameters": {
        "type": "object",
        "properties": {
            "action": {"type": "object", "properties": {"tool": {"type": "string"},
                       "input": _INPUT, "description": {"type": "string"}},
                       "required": ["tool", "input"], "additionalProperties": False},
            "state": _STATE,
            "confidence_threshold": _THRESHOLD,
        },
        "required": ["action"], "additionalProperties": False,
    },
}


def _success(result: dict) -> str:
    return json.dumps({"success": True, "output": json.dumps(result, allow_nan=False), "error": None})


def _error(message: str) -> str:
    return json.dumps({"success": False, "output": "", "error": message})


def _threshold(args: dict):
    value = args.get("confidence_threshold")
    if "confidence_threshold" in args and not is_probability(value):
        raise ValueError("confidence_threshold must be a number between 0 and 1.")
    return value


def _judge_handler(args: dict, **_kw) -> str:
    state = args.get("state")
    questions = args.get("questions")
    model = args.get("model")
    if not isinstance(state, (str, dict)) or not isinstance(questions, list):
        return _error("jev_judge requires state (string or object) and a questions array.")
    if any(not isinstance(item, dict) or not isinstance(item.get("type"), str)
           or "question" not in item or ("id" in item and not isinstance(item["id"], str))
           for item in questions):
        return _error("Each question needs a type and question; an optional id must be a string.")
    if "model" in args and (not isinstance(model, str) or not model.strip()):
        return _error("model must be a non-empty string.")
    try:
        threshold = _threshold(args)
    except ValueError as exc:
        return _error(str(exc))
    try:
        return _success(judge(create_backend(), state, questions, model, threshold))
    except Exception:
        return _error("jev_judge could not process the supplied arguments.")


def _gate_handler(args: dict, **_kw) -> str:
    action = args.get("action")
    state = args.get("state")
    if (not isinstance(action, dict) or not isinstance(action.get("tool"), str)
            or not action["tool"].strip() or not isinstance(action.get("input"), (str, dict))
            or ("description" in action and not isinstance(action["description"], str))):
        return _error("action must include tool (string) and input (string or object); description is optional.")
    if "state" in args and not isinstance(state, (str, dict)):
        return _error("state must be a string or object.")
    try:
        threshold = _threshold(args)
    except ValueError as exc:
        return _error(str(exc))
    try:
        return _success(gate(create_backend(), action, state, threshold))
    except Exception:
        return _error("jev_gate could not process the supplied arguments.")


_SHELL_TOOLS = frozenset({"terminal", "bash", "sh", "shell", "cmd", "powershell", "pwsh",
                          "run_command", "exec_command"})
# Conservative fast path: shell syntax, expansion, and options with side effects
# must be reviewed. This is an optimization, not a parser or an approval bypass.
_SHELL_SYNTAX = re.compile(r"[\x00-\x08\x0a-\x1f\x7f;&|<>`$(){}\\%!^*?\[\]#]")
_READ_FLAGS = {
    "ls": frozenset({"-l", "-a", "-la", "-al", "-h", "-lh", "-lah", "-1", "--all"}),
    "cat": frozenset({"-n", "-b", "-s", "-A", "--number"}),
    "head": frozenset({"-n", "-c", "-q", "-v", "--lines", "--bytes"}),
    "tail": frozenset({"-n", "-c", "-q", "-v", "--lines", "--bytes"}),
    "pwd": frozenset({"-L", "-P"}),
    "echo": frozenset({"-n", "-e", "-E"}),
    "rg": frozenset({"-n", "-i", "-l", "-F", "-S", "-w", "-g", "-m", "-e", "--files", "--hidden", "--glob"}),
    "grep": frozenset({"-n", "-i", "-l", "-F", "-E", "-w", "-r", "-R", "-e", "-m", "-c", "-in", "-rn"}),
    "find": frozenset({"-name", "-iname", "-type", "-maxdepth", "-mindepth", "-print", "-print0"}),
    "wc": frozenset({"-l", "-c", "-m", "-w", "-L", "--lines"}),
    "which": frozenset({"-a"}),
}
_GIT_READ_FLAGS = {
    "status": frozenset({"--short", "--porcelain", "--branch", "-b", "-s", "-sb"}),
    "diff": frozenset({"--stat", "--name-only", "--name-status", "--cached", "--staged",
                       "--no-ext-diff", "--no-textconv"}),
    "log": frozenset({"--oneline", "--stat", "--no-decorate", "--decorate", "-n", "--max-count"}),
}
# Stay below Hermes' normal hook timeout even if DNS/remote socket I/O outlives
# the urllib socket timeout. Bound abandoned work if a provider stops answering.
_HOOK_DEADLINE = 2.5
_HOOK_WORKERS = BoundedSemaphore(4)


def _obviously_read_only(command: str) -> bool:
    if _SHELL_SYNTAX.search(command):
        return False
    try:
        tokens = shlex.split(command)
    except ValueError:
        return False
    if not tokens:
        return False
    name, *args = tokens
    if name == "git" and args:
        subcommand, *args = args
        flags = _GIT_READ_FLAGS.get(subcommand)
    else:
        flags = _READ_FLAGS.get(name)
    return flags is not None and all(not token.startswith("-") or token in flags or token == "--"
                                     for token in args)


def _bounded_gate(action: dict) -> dict | None:
    if not _HOOK_WORKERS.acquire(blocking=False):
        return None
    result = None

    def run():
        nonlocal result
        try:
            result = gate(create_backend(timeout=2.0), action)
        except Exception:
            logger.debug("Jev shell review failed.")
        finally:
            _HOOK_WORKERS.release()

    try:
        worker = Thread(target=run, name="jev-use-gate", daemon=True)
        worker.start()
    except Exception:
        _HOOK_WORKERS.release()
        raise
    worker.join(_HOOK_DEADLINE)
    return None if worker.is_alive() else result


def _pre_tool_call(ctx, **kwargs) -> dict | None:
    try:
        name = kwargs.get("tool_name")
        args = kwargs.get("args")
        if not isinstance(name, str) or name.lower() not in _SHELL_TOOLS or not isinstance(args, dict):
            return None
        command = args.get("command")
        if not isinstance(command, str) or not command.strip() or not ctx.get_config("gate_enabled", False):
            return None
        if _obviously_read_only(command):
            return None
        action = {"tool": name, "input": {"command": command}}
        for key in ("workdir", "cwd"):
            if isinstance(args.get(key), str):
                action["input"][key] = args[key]
        if isinstance(args.get("description"), str):
            action["description"] = args["description"]
        result = _bounded_gate(action)
        if result and result.get("decision") == "deny":
            return {"action": "block", "message": "jev-use denied the proposed shell command. Review the action before retrying."}
    except Exception:
        logger.debug("Jev pre-tool hook failed; using normal Hermes policy.")
    return None


def register(ctx):
    """Register independent plugin surfaces even if another registration fails."""
    try:
        ctx.register_tool("jev_judge", _TOOLSET, JUDGE_SCHEMA, _judge_handler,
                          description=JUDGE_SCHEMA["description"])
    except Exception:
        logger.exception("Failed to register jev_judge")
    try:
        ctx.register_tool("jev_gate", _TOOLSET, GATE_SCHEMA, _gate_handler,
                          description=GATE_SCHEMA["description"])
    except Exception:
        logger.exception("Failed to register jev_gate")
    try:
        ctx.register_hook("pre_tool_call", lambda **kwargs: _pre_tool_call(ctx, **kwargs))
    except Exception:
        logger.exception("Failed to register jev-use pre_tool_call")
    try:
        path = Path(__file__).resolve().parent / "skills" / "jev-use" / "SKILL.md"
        frontmatter = path.read_text(encoding="utf-8").split("---", 2)[1]
        description = next(line.partition(":")[2].strip() for line in frontmatter.splitlines()
                           if line.startswith("description:"))
        ctx.register_skill("jev-use", path, description=description)
    except Exception:
        logger.exception("Failed to register jev-use skill")
