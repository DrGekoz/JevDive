"""cua-driver over MCP stdio, in about a hundred lines of JSON-RPC.

MCP's stdio transport is one JSON-RPC message per line. JevDive only needs
``initialize``, ``tools/list`` and ``tools/call``, so this speaks that directly
instead of pulling in an SDK. The driver runs with ``--legacy-mcp`` so the tool
names stay stable (get_window_state, click, parse_visual_regions, ...).
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Mapping

from .. import __version__

PROTOCOL_VERSION = "2025-06-18"
CLIENT = {"name": "jevdive", "version": __version__}  # follows the package, never drifts


class DriverError(RuntimeError):
    """The driver refused a tool call or the connection failed."""

    def __init__(self, message: str, code: str | None = None) -> None:
        super().__init__(message)
        self.code = code


def driver_binary() -> Path:
    """cua-driver from JevDive's managed Setup folder, else CUA_DRIVER_BIN, else PATH.

    The managed copy comes first on purpose: other tools on a machine export
    CUA_DRIVER_BIN for their own older driver, and JevDive pins 0.84 for the
    legacy tool surface it calls.
    """
    from jevdive.setup import Setup

    candidate = Setup().path_for("cua-driver") / ("cua-driver.exe" if os.name == "nt" else "cua-driver")
    if candidate.is_file():
        return candidate
    override = os.environ.get("CUA_DRIVER_BIN", "").strip()
    return Path(override) if override else Path("cua-driver")


class Driver:
    """One persistent MCP session with cua-driver."""

    def __init__(self, binary: Path | str | None = None, *, args: tuple[str, ...] = ("mcp", "--legacy-mcp")) -> None:
        self.binary = str(binary or driver_binary())
        self.args = list(args)
        self._proc: subprocess.Popen[str] | None = None
        self._lock = threading.Lock()
        self._next_id = 0
        self.tools: dict[str, Mapping[str, Any]] = {}

    # -- lifecycle ---------------------------------------------------------------

    def start(self) -> "Driver":
        if self._proc is not None:
            return self
        try:
            self._proc = subprocess.Popen(
                [self.binary, *self.args],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                bufsize=1,
            )
        except OSError as error:
            raise DriverError(f"cua-driver could not start: {error}") from error
        init = self._call("initialize", {"protocolVersion": PROTOCOL_VERSION, "capabilities": {}, "clientInfo": CLIENT})
        if not isinstance(init, dict):
            raise DriverError("cua-driver did not answer initialize")
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        listed = self._call("tools/list", {})
        self.tools = {tool["name"]: tool for tool in listed.get("tools", []) if isinstance(tool, dict) and "name" in tool}
        return self

    def close(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
            proc.wait(timeout=5)
        except Exception:
            proc.kill()

    def __enter__(self) -> "Driver":
        return self.start()

    def __exit__(self, *_exc) -> None:
        self.close()

    # -- JSON-RPC ----------------------------------------------------------------

    def _send(self, message: dict) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None:
            raise DriverError("cua-driver is not running")
        with self._lock:
            proc.stdin.write(json.dumps(message) + "\n")
            proc.stdin.flush()

    def _call(self, method: str, params: Mapping[str, Any], timeout: float = 60.0) -> Any:
        proc = self._proc
        if proc is None or proc.stdout is None:
            raise DriverError("cua-driver is not running")
        self._next_id += 1
        wanted = self._next_id
        self._send({"jsonrpc": "2.0", "id": wanted, "method": method, "params": dict(params)})
        deadline = time.monotonic() + timeout
        while True:
            if time.monotonic() > deadline:
                raise DriverError(f"cua-driver did not answer {method} in {timeout:.0f}s", "timeout")
            line = proc.stdout.readline()
            if not line:
                raise DriverError("cua-driver closed the connection", "closed")
            try:
                message = json.loads(line)
            except ValueError:
                continue  # stray log line on stdout
            if message.get("id") != wanted:
                continue  # a notification or a late answer to something else
            if "error" in message:
                error = message["error"]
                raise DriverError(str(error.get("message", error)), str(error.get("code", "")) or None)
            return message.get("result")

    # -- tools -------------------------------------------------------------------

    def call(self, name: str, arguments: Mapping[str, Any] | None = None, *, timeout: float = 60.0) -> dict[str, Any]:
        """Call one driver tool and return its structured result."""
        if self._proc is None:
            self.start()
        result = self._call("tools/call", {"name": name, "arguments": dict(arguments or {})}, timeout)
        if not isinstance(result, dict):
            raise DriverError(f"{name} returned no result")
        structured = result.get("structuredContent")
        data = structured if isinstance(structured, dict) else {}
        if result.get("isError") or data.get("effect") == "refused" or data.get("status") == "refused":
            error = data.get("error")
            code = error.get("code") if isinstance(error, dict) else None
            if not isinstance(code, str) or not code:
                code = data.get("code")
            text = " ".join(str(item.get("text", "")) for item in result.get("content", []) if isinstance(item, dict))
            raise DriverError(f"{name} refused: {text or data or 'no detail'}", code if isinstance(code, str) and code else None)
        if not isinstance(structured, dict):
            raise DriverError(f"{name} returned no structured result")
        return structured
