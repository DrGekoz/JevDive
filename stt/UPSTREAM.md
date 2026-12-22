# jevdive-stt: a fork of Handy's Rust crate

Upstream: Handy (cjpais/Handy), MIT, commit cbde284 (v0.10.3), src-tauri/.
Licence: MIT, see LICENSE-Handy (the original copyright and permission notice).

Changes for JevDive:
- tauri.conf.json frontendDist points at the placeholder `dist/` (the sidecar has no window).
- a `jevdive-stt` binary: headless `--stream-jsonl` (partials and finals as JSON lines on
  stdout, `stop` and `select-model <id>` on stdin), keeping Handy's `--transcribe-file` batch
  path, VAD and capability probing. No Tauri window, no tray.
- build.ps1: the Windows release build (cmake from the JevDive venv, CMAKE_POLICY_VERSION_MINIMUM=3.5).
- transcribe-cpp on Windows x86_64 is built CPU-only (`default-features = false`: no Vulkan,
  no DLLs beside the exe). Upstream ships the Vulkan/dynamic-backends combo there.
- build.rs reads the tray strings from `locales/`.

Files added by the fork (no upstream file was changed beyond the points above):

| File | What it is |
| --- | --- |
| `src/bin/jevdive-stt.rs` | The headless sidecar binary. First handles `engine_supervisor::is_worker_invocation()` (`--transcribe-worker` -> `run_worker()`), then parses its own clap args: `--stream-jsonl`, `--model <id>`, `--transcribe-file <wav>`, `--jsonl`, `--list-models`, plus `--audio-file <wav>` (WAV replay harness for the protocol test), `--device <name>` and `--models-dir <dir>`. `--stream-jsonl` loads the model through `EngineSupervisor`, opens the microphone through handy-recorder with Handy's `CaptureSink`/`CaptureVad` VAD, feeds the supervisor stream and prints `partial`/`final` JSON lines; stdin carries `stop` and `select-model <id>`. Non-streaming models (and an empty or failed stream) run the batch path over the recorded utterance so a `final` still arrives. Model files are looked up by catalog id in JevDive's `<data>/models/stt`, config `stt_models_dir`, Handy's models dir, and next to the exe: the binary has no Tauri `AppHandle`, so it cannot build `ModelManager` and does the same id -> file lookup itself. |
| `tests/stream_jsonl.md` | WAV-through harness description: the 16 kHz mono sample WAV, the exact commands, the expected JSON lines, and the binary-size and MIT licence notes. |
| `build.ps1` | Windows release build: prepends `.venv\Scripts` (cmake) to PATH, sets `CMAKE_POLICY_VERSION_MINIMUM=3.5`, runs `cargo build --release --locked --bin jevdive-stt`, copies `target\release\jevdive-stt.exe` to `stt\bin\jevdive-stt.exe` and prints its size. |
| `bin/jevdive-stt.exe` | Build output (created by `build.ps1`). |

Other fork edits:
- `Cargo.toml`: `[[bin]]` entries for the existing `handy` bin (`src/main.rs`) and the new `jevdive-stt` bin (`src/bin/jevdive-stt.rs`), and the CPU-only `transcribe-cpp` dependency above.
- `src/catalog/catalog.json` (upstream, unchanged) is embedded in `jevdive-stt` with `include_str!` to map model ids to file names; it is not a new file.
- `tauri.conf.json`: `windows: []`, placeholder `dist/`.
