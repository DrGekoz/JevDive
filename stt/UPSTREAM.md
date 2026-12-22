# jevdive-stt: a fork of Handy's Rust crate

Upstream: Handy (cjpais/Handy), MIT, commit cbde284 (v0.10.3), src-tauri/.
Licence: MIT, see LICENSE-Handy (the original copyright and permission notice).

Changes for JevDive:
- tauri.conf.json frontendDist points at the placeholder `dist/` (the sidecar has no window).
- a `jevdive-stt` binary: headless `--stream-jsonl` (partials and finals as JSON lines on
  stdout, `stop` and `select-model <id>` on stdin), keeping Handy's `--transcribe-file` batch
  path, VAD and capability probing. No Tauri window, no tray.
- build.ps1: the Windows release build (cmake from the JevDive venv, CMAKE_POLICY_VERSION_MINIMUM=3.5).
