"""Rotating log file and crash capture, so users can attach logs to bug reports."""

from __future__ import annotations

import logging
import os
import sys
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path

from jevdive.config import config_dir

log = logging.getLogger("jevdive")


def private(text: str) -> str:
    """What the user said, or an answer, as it goes in the log: only its length, since the microphone is always
    on and logs end up in bug reports. Set JEVDIVE_LOG_WORDS=1 to log the words while debugging."""
    return text if os.environ.get("JEVDIVE_LOG_WORDS") else f"({len(text)} characters)"


def log_file() -> Path:
    return config_dir() / "logs" / "jevdive.log"


def setup_logging(verbose: bool = False) -> Path:
    path = log_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(path, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(threadName)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.addHandler(handler)
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    for noisy in ("httpx", "httpcore", "openai", "PIL", "onnxruntime"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    def excepthook(exc_type, exc, tb):
        log.critical("Unhandled exception", exc_info=(exc_type, exc, tb))
        sys.__excepthook__(exc_type, exc, tb)

    def thread_excepthook(args):
        log.critical("Unhandled exception in %s", args.thread, exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    sys.excepthook = excepthook
    threading.excepthook = thread_excepthook
    return path
