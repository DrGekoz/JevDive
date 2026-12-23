<p align="center">
  <img src="docs/assets/logo-256.png" width="112" alt="JevDive logo">
</p>

<h1 align="center">JevDive</h1>

<p align="center">
  <b>Tell your computer what to do. Watch it happen.</b><br>
  A desktop agent driven by a <i>System One decision model</i> through CUA Driver: it sees your screen, clicks, types and draws on top of your apps.<br>
  Windows · Jev, Kev, Drex, Cua-S1 decision models · voice call mode
</p>

<p align="center">
  <a href="LICENSE"><img alt="MIT license" src="https://img.shields.io/badge/license-MIT-ff5a1f"></a>
  <img alt="Python 3.10+" src="https://img.shields.io/badge/python-3.10%2B-ff5a1f">
  <img alt="status v0.5.3" src="https://img.shields.io/badge/status-v0.5.3-12100e">
</p>

---

**Built on top of** [Handy](https://github.com/cjpais/handy) (MIT) · [cua / cua-driver](https://github.com/trycua/cua) (MIT) · [Kev](https://github.com/jaredpalmer/kev) (MIT) · [llama.cpp](https://github.com/ggml-org/llama.cpp) (MIT) · [Magnitude](https://github.com/magnitudedev/magnitude) (Apache 2.0) · [Hugging Face hub](https://github.com/huggingface/huggingface_hub) (Apache 2.0) · [HuggingFaceModelDownloader](https://github.com/bodaay/HuggingFaceModelDownloader) (Apache 2.0) · [Kokoro](https://github.com/thewh1teagle/kokoro-onnx) (Apache 2.0) · [Kev-4B Artemis GGUF](https://huggingface.co/turintech/Kev-4B-Artemis-GGUF). Full attributions in [NOTICE](NOTICE).

## What JevDive is

The desktop shell (Electron UI, overlays, hotkeys, safety gate, Python engine) runs on a decision model: instead of a vision LLM guessing clicks, a **System One decision model** answers a closed-choice question each step, and **cua-driver** performs the action and shows its cursor on screen.

Three models, three jobs:

| Role | Who does it | What it does |
| --- | --- | --- |
| Decision model | Jev (TypeSafe), OpenJev-compatible, nace.ai Drex, local Kev (0.5B-27B), Cua-S1-4B | Picks the next action from a closed candidate table. Drives the computer. |
| LLM | Any OpenAI-compatible provider, or local models through Magnitude | Only composes text to type ("write a good prompt about X"). Never clicks. |
| STT | Handy's models (Whisper, Parakeet, streaming models) | Turns speech into text. Streaming models feed partials to the decision model immediately. |

Both the decision model and the LLM have **ordered fallback chains** (default: Jev -> local Kev-4B -> Kev-0.8B): a quota, timeout or transport error moves to the next provider mid-task and the task carries on.

## Roadmap

| Version | Ships |
| --- | --- |
| **v0.1.0** | Rebrand, tabbed Settings (Decision Model · LLM · Voice & STT · General) with remappable keybinds and themes, Setup (managed venv + pinned llama-server and cua-driver), closed-candidate decision loop over cua-driver (mock and local Kev providers), local Kev servers, fallback chain, Decision Model downloader |
| **v0.2.0** | LLM tab + text composer, Magnitude local LLM integration (hardware recommendations, drafters, tok/s ranking) |
| **v0.3.0** | Handy fork (`jevdive-stt.exe --stream-jsonl`), Voice & STT tab, Kokoro TTS (off by default), live partials |
| **v0.4.0** | Call mode (Ctrl+Shift+Space starts a continuous voice session), voice Allow gate |
| **v0.5.0** | Conversational context gate: ignores side conversations, asks when unsure, name override |
| **v0.5.1** | Context gate confidence threshold in Settings (default 0.6) |
| **v0.5.2** | Kokoro is the only speaking engine: the Pocket TTS path and PyTorch are gone, `speak` installs kokoro-onnx, a config from the Pocket era still loads |
| **v0.5.3** | Speech models from Hugging Face: the GGUF header is read over HTTP and only a transcribe.cpp architecture can be downloaded (an incompatible file is refused); the sidecar's stderr is drained; the sidecar model and the API transcription model are separate settings |
| **v0.5.4** | The Decision Model tab is live: Hugging Face model search and checksum-verified downloads, the default chain Jev -> local Kev-4B -> Kev-0.8B, a watchdog that restarts a crashed Kev server once, falls back to Kev-0.8B, then reports it unhealthy, and Test against the real providers |
| **v0.5.5** | The Magnitude panel works against JevDive's own engine: recommendations come from the engine's assessment of the catalog for this GPU (sorted by estimated decode speed, with size, context and GPU/RAM/disk placement), loaded state from its instances, download-then-load in one action, free VRAM measured live so a model that will not fit the local decision model is refused up front, and the LLM switching away unloads it |
| **v0.5.6** (this release) | A local decision-model GGUF is read at its header before llama-server is handed it: a stub, a half-written download or an HTML error page (which llama-server only calls "failed to load model", minutes later, with its stderr hidden) is refused up front with the exact bytes missing, the drafter is checked the same way, and `jevdive doctor` reports every local model file |

v0.5.0 completed the first design pass: every feature in the design spec now ships.

The full design is in [docs/ultrapowers/specs/2026-12-22-jevdive-design.md](docs/ultrapowers/specs/2026-12-22-jevdive-design.md).

## What works today

- Clicks, double-clicks, drags, scrolls, types and presses shortcuts in whatever app is in front
- Reads the controls of the app in front through Windows UI Automation (password fields excluded)
- Draws on a transparent overlay: circles, boxes, arrows, labels, captions
- Picks up the active window and selected text when summoned
- Review gate: send, post, pay, delete, submit and destructive shortcuts wait for **Allow**
- Stop any time: the shortcut again, Esc twice, or **Stop**
- Keys in Windows Credential Manager, never in `config.json`
- GPU-only local inference: the managed llama-server is the CUDA build, `jevdive gpu` and `jevdive doctor` verify the GPU and the CUDA build, and any launch goes through `gpu.llama_args` (`--device CUDA0 --gpu-layers 99`, flash attention on, drafter speculation when given) - there is no CPU fallback
- Local LLMs through a bundled Magnitude engine: Setup installs `magnitude-inference` from Magnitude's release, `jevdive magnitude start` runs it as JevDive's sidecar (own model store and cache), `jevdive magnitude explore`/`pull` download models through the engine's own API (with drafter pairing), and `provider: magnitude` talks to it over the OpenAI-compatible API - no Magnitude app or CLI needed
- Decision loop: reads the focused window through cua-driver, builds a closed candidate table from its controls, asks a decision model (deterministic mock, a local Kev-4B llama-server over `/v1/systemone`, nace.ai Drex or TypeSafe Jev), validates the answer, gates risky clicks behind Allow, clicks through the driver and verifies the change from a fresh observation
- Decision Model tab: provider rows with keys (in the credential store) and live status, a chain editor (↑/↓), a Test button that sends a fixed choice and shows the pick, confidence and latency, the local Kev models with a fits-your-GPU badge, and a Hugging Face GGUF search with resumable sha256-checked downloads
- LLM text composer: the decision loop's `type-text` candidate asks the LLM chain for the literal text, shows it in an editable Allow gate and types it through cua-driver; the LLM never dispatches actions
- Text chain in the LLM tab: the active provider writes first, then its own ordered chain (add, reorder, remove) fails over on a timeout, a 429, an empty balance or a missing key
- Magnitude panel in the LLM tab: engine status, installed models with estimated tok/s, the catalog with downloads, unload, and a fits-alongside VRAM note that accounts for the local decision model
- STT sidecar `jevdive-stt` (Handy fork, `stt/`): headless `--stream-jsonl` partials/finals over stdout, `stop` and `select-model` on stdin, batch `--transcribe-file` fallback; CPU-only transcribe.cpp build script (`stt/build.ps1`)
- Spoken captions through Kokoro v1.0 via kokoro-onnx (onnxruntime, no PyTorch; models download on first use), off by default: tick "Say captions out loud" and pick one of the 28 voices in the Voice & STT tab, click to hear it
- Context gate: with wake-word mode off, speech is classified command / side-conversation / unclear before anything acts ("Jev" forces command; below 0.6 confidence asks "Did you mean me?"; ignored speech stays in the rolling context, dimmed in the bar)
- Call mode: Ctrl+Shift+Space opens a call that stays open — each utterance continues the same goal and CUA history, the mic button becomes Stop, and the keybind, Esc-Esc or Stop ends it; silence never ends it
- Voice Allow gate: while an Allow prompt waits, saying "granted" (or your own words, editable in Voice & STT) approves it and "no" refuses; speech that began before the prompt never counts
- Live partials: a partial from jevdive-stt steers the decision loop's goal before the sentence ends (one `transcript` history marker, the final replaces it in place); non-streaming models use the batch path
- Voice & STT tab: Handy's bundled speech-model catalog (84 models, curated picks first, size, quant, speed, languages, streaming or batch), resumable sha256-checked model downloads, the jevdive-stt sidecar with Start/Stop and model switching, live partial/final text and a microphone level bar
- Speech models from anywhere on Hugging Face: search the GGUF speech repos, and every file is read at its header over HTTP first - `general.architecture` must be one transcribe.cpp loads (whisper, parakeet, canary, qwen3_asr, voxtral ...), shown as a Compatible/Incompatible badge with the architecture, and an incompatible file is refused before any bytes move (an LLM's `qwen3` or `llama` GGUF, or NeMo's `asr`, never downloads). A model the catalog does not know is listed under its file name and can be started like any other
- Local Kev servers: one supervised local decision-model server at a time (Kev-4B/9B/27B on the CUDA llama-server, Kev-0.8B via kev.serve, Cua-S1-4B), switched by model with a VRAM wait, one restart after a crash then unhealthy, and no orphan left on exit
- A GGUF is checked before anything runs: its header, metadata and every tensor description are read (the weights never are), the exact length the file must be is compared with what is on disk, and a stub, a half-written download or an HTML page saved as a model is refused with the bytes missing instead of llama-server's silent "failed to load model"; the drafter is checked the same way and `jevdive doctor` reports every local model file
- Ordered fallback chain across decision providers (`decision_fallback`): a timeout, 402/429, quota, transport, malformed answer or setup error moves to the next provider mid-task and the goal and history carry on; abstain, reobserve and low confidence stay put; switches are logged with from/to/reason/time
- Settings split into Decision Model, LLM, Voice & STT and General tabs; everything saves to one config and survives a restart
- General: call toggle (default Ctrl+Shift+Space; press it again to stop), stop key pressed twice (default Esc), cursor speed, review-every-action, selection capture, your rules, and a Paper / Night / Follow Windows theme that repaints the bar and settings at once
- Setup under General → This PC: one folder holds JevDive's own Python environment plus pinned, checksum-verified llama-server and cua-driver, with live download progress, resume and retry

## Quick start (from source)

Python 3.10+ and Node 22.

```bash
git clone https://github.com/DrGekoz/JevDive.git
cd JevDive
python -m venv .venv
# Windows: .venv\Scripts\activate    macOS/Linux: source .venv/bin/activate
pip install -e ".[dev,typesafe]"   # dev = pytest; typesafe = the TypeSafe Jev SDK (the default cloud decision provider)

jevdive init --provider openai        # provider setup (LLM tab lands in v0.2)
jevdive doctor --ping                 # checks screen capture, input, key, model
jevdive setup                         # shows the managed environment (venv, llama-server, cua-driver)
jevdive setup install                 # installs or repairs it in %LOCALAPPDATA%\JevDive

jevdive decide "press Seven" --provider mock                       # one decision-loop task on the focused window
jevdive decide "press Nine" --provider kev --base-url http://127.0.0.1:8010   # same, answered by a local Kev-4B llama-server

jevdive gpu                           # GPU + CUDA llama-server check (local models never run on the CPU)
jevdive magnitude start               # start JevDive's own Magnitude engine on 127.0.0.1:10101
jevdive magnitude status              # the engine, version, loaded model, and whether it is ours
jevdive magnitude explore             # catalog: models this GPU can run, size, and the drafter each pairs with
jevdive magnitude pull <model-id>     # add a catalog model and download it (model + projector + drafter)
jevdive magnitude models              # what is installed and its state
jevdive magnitude drafter <model> none   # pair a model with its drafter (auto) or turn drafting off
jevdive magnitude stop                # stop the engine on the port
```

Local LLMs run on **Magnitude's inference engine, bundled with JevDive** (`provider: magnitude`,
OpenAI-compatible at `http://127.0.0.1:10101/v1`; port 10101 is JevDive's own, so the engine never
collides with Magnitude's desktop app on 10100). Setup installs the engine binary
(`magnitude-inference.exe` plus its NVRTC runtime and model-planning catalog, pinned by SHA-256 from
Magnitude's GitHub release) into JevDive's own tools folder, and `jevdive magnitude start` runs it as
JevDive's sidecar with JevDive's own model store and cache - Magnitude's desktop app and CLI are not
needed. The engine is its own Rust inference stack, not llama-server: it picks the quant that fits
this GPU, pairs each model with a drafter for speculative decoding (MTP, DFlash, DSpark, DFlash2,
LiLiCorr) and streams experts when a model is bigger than VRAM. The local Kev decision servers run on
llama-server's CUDA build with the same speed-ups: flash attention, continuous batching, explicit KV
cache type and `--spec-type` with a draft model (`gpu.llama_args`).

The LLM tab's Magnitude panel reads the engine's own assessment of the catalog for this PC: the models
that fit, sorted by estimated decode speed and the context it fits at, with their download size and where
their weights sit (GPU, RAM, disk). Picking one downloads it with its recommended drafter, loads it and
makes it the provider's model; the composer then writes text against it (local models compose with
thinking turned off, which is what a literal-text call wants). The panel measures free VRAM live and flags
any model that will not fit beside the local Kev decision model, and switching the LLM away from Magnitude
unloads its model so nothing is left holding VRAM.

Desktop shell:

```bash
cd desktop
npm install
npm start
```

The engine lives in `.venv`; set `JEVDIVE_PYTHON` to use another interpreter.
`jevdive setup` keeps its own copy of the environment and tools in `%LOCALAPPDATA%\JevDive` (`JEVDIVE_DATA` overrides it), separate from the system Python.
`JEVDIVE_*` environment variables override the config file, which lives in `~/.jevdive/config.json`.

## How it fits together

`desktop/` is the Electron shell (bar, overlay, settings, tray) and speaks JSON lines to `jevdive engine` over stdin/stdout. The engine holds the decision loop, provider chain, local model servers and (from v0.3) the STT sidecar. See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## License

MIT. See [LICENSE](LICENSE) and upstream credits in [NOTICE](NOTICE).
