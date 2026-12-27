"""Best-effort JSONL tracing for the decision loop."""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path

log = logging.getLogger(__name__)


class JsonlTrace:
    """Append timestamped events without letting logging failures stop a run."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def __call__(self, event: dict) -> None:
        """Append one UTF-8 JSON object with Unix time and the event payload."""
        try:
            line = json.dumps({"time": time.time(), "event": event}, ensure_ascii=False, allow_nan=False)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8", newline="\n") as stream:
                stream.write(line + "\n")
        except Exception:
            log.debug("could not append decision trace %s", self.path, exc_info=True)
