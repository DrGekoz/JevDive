<p align="center">
  <img src="docs/assets/logo-256.png" width="112" alt="JevDive logo">
</p>

<h1 align="center">JevDive</h1>

<p align="center">
  <b>Tell your computer what to do. Watch it happen.</b><br>
  A Windows desktop agent driven by a <i>System One decision model</i> through CUA Driver: it reads your screen, clicks, types, speaks and draws on top of your apps.<br>
  Windows · Jev, Kev, Drex, Cua-S1 decision models · local or cloud · voice call mode
</p>

<p align="center">
  <a href="LICENSE"><img alt="MIT license" src="https://img.shields.io/badge/license-MIT-ff5a1f"></a>
  <img alt="Python 3.10+" src="https://img.shields.io/badge/python-3.10%2B-ff5a1f">
  <img alt="Node 22" src="https://img.shields.io/badge/node-22-ff5a1f">
  <img alt="status v0.9.1" src="https://img.shields.io/badge/status-v0.9.13-12100e">
</p>

---

**Built on top of** [Handy](https://github.com/cjpais/handy) (MIT) · [cua / cua-driver](https://github.com/trycua/cua) (MIT) · [Kev](https://github.com/jaredpalmer/kev) (MIT) · [llama.cpp](https://github.com/ggml-org/llama.cpp) (MIT) · [Magnitude](https://github.com/magnitudedev/magnitude) (Apache 2.0) · [Hugging Face hub](https://github.com/huggingface/huggingface_hub) (Apache 2.0) · [Kokoro](https://github.com/thewh1teagle/kokoro-onnx) (MIT) · [uv](https://github.com/astral-sh/uv) (Apache 2.0) · [Kev-4B Artemis GGUF](https://huggingface.co/turintech/Kev-4B-Artemis-GGUF). Full attributions in [NOTICE](NOTICE).

## What JevDive is

An Electron shell, a transparent overlay, a safety gate and a Python engine over three models, each with one job:

| Role | Who does it | What it does | Where it runs |
| --- | --- | --- | --- |
| Decision model | Jev (TypeSafe), OpenJev-compatible, nace.ai Drex, local Kev (0.5B-27B), Cua-S1-4B | Picks the next action from a **closed candidate table**. Drives the computer. | Cloud or GPU |
| LLM (System 2) | Any OpenAI-compatible **vision** provider, or local vision models through a bundled Magnitude engine | Reads the screenshot and composes text to type ("write a good prompt about X"). Never clicks. | Cloud or GPU |
| STT | Handy's 84-model catalog (Whisper, Parakeet, streaming models) | Turns speech into text; streaming models steer the goal mid-sentence. | CPU |
| TTS | Kokoro v1.0 (28 voices, optional) | Says captions out loud. | CPU |

The point of the split: a decision model asked a closed choice cannot hallucinate a coordinate. Every click is one of the candidates built from the focused window's own controls, then validated, gated behind Allow if it is risky, performed by cua-driver and verified from a fresh observation.

Both the decision model and the LLM support **ordered fallback chains**: a quota, 402/429, timeout, transport error or malformed answer moves to the next provider mid-task and the goal and history carry on. The decision model ships with **Jev (TypeSafe) alone** - nothing is tried behind your back, so a Jev failure is reported as it happened - and a fallback (OpenJev-compatible, Drex, local Kev, Cua-S1) is added deliberately in the Decision Model tab's chain editor.

## Use cases

- **Write into anything.** A floating bar over whatever app is in front: hold the key, say it, and the text lands in the field you were already in - including apps with no API and no accessibility support worth the name.
- **"Write me a good prompt about ..."** The type-text candidate asks the LLM chain for the literal text, shows it in an editable Allow gate, and types exactly what you approved. With a screenshot attached the LLM is looking at the same thing you are.
- **Repetitive, exact, multi-step clicking.** A form, a table, a settings tree: the model re-observes after every action, so a screen that changed under it is re-read instead of guessed at.
- **Point at what you mean.** Circle, box, arrow, label or caption over the live screen - for explaining something, for a demo, or for a standup.
- **Hands-free.** Call mode keeps one goal and one CUA history open across many utterances; the context gate drops the side conversation and only acts on what was meant for it.
- **Local, offline, no account.** GPU-only local decision models, a bundled Magnitude engine for local vision LLMs, local STT and Kokoro - the only thing that ever needs cloud keys is the cloud provider you add yourself.
- **When it is about to do something irreversible** (send, post, pay, submit, delete) it stops and waits for Allow, by click or by saying "granted".

## Screenshots

<p align="center">
  <img src="docs/screenshots/settings-llm.png" width="49%" alt="LLM tab: JevDive Inference with VRAM headroom and Start engine">
  <img src="docs/screenshots/settings-llm-models.png" width="49%" alt="LLM tab: recommended local models with dot-point stat bars">
</p>
<p align="center">
  <img src="docs/screenshots/settings-llm-provider.png" width="49%" alt="LLM tab: Model field beside Fetch models and Add to chain, with the Vision tick">
  <img src="docs/screenshots/settings-voice-download.png" width="49%" alt="Voice and STT tab: speech models with stat bars and a download in progress">
</p>
<p align="center">
  <img src="docs/screenshots/settings-voice-models.png" width="49%" alt="Voice and STT tab: more speech models, each with its own bar and percentage while downloading">
  <img src="docs/screenshots/settings-decision-download.png" width="49%" alt="Decision Model tab: Kev model downloads with a progress bar and percentage on the card">
</p>
<p align="center">
  <img src="docs/screenshots/settings-decision.png" width="49%" alt="Decision Model tab: provider cards with Model, Chain, Kind and Key dot-point stats">
  <img src="docs/screenshots/settings-decision-models.png" width="49%" alt="Decision Model tab: local Kev models with Context and VRAM bars">
</p>
<p align="center">
  <img src="docs/screenshots/settings-general.png" width="49%" alt="General tab: hotkey, cursor speed and instructions">
  <img src="docs/screenshots/settings-general-setup.png" width="49%" alt="General tab: the Setup component list and its versions">
</p>
<p align="center">
  <img src="docs/screenshots/settings-voice-active.png" width="49%" alt="Speaking back: Active once Say captions out loud is ticked and the voice is loaded">
  <img src="docs/screenshots/settings-voice-available.png" width="49%" alt="Speaking back: Available when the voice is downloaded but captions are not ticked">
</p>

## Stats

**JevDive itself** (v0.11.0, `git rev-list --count HEAD` = 85 commits, 32 tagged releases):

| | |
| --- | --- |
| Engine | 18,181 lines of Python across 63 modules (`src/jevdive/`) |
| Desktop shell | 5,174 lines of TypeScript (`desktop/src/`, Electron + electron-forge) |
| STT sidecar | a fork of Handy: 39,358 lines of Rust under `stt/`, shipped as `jevdive-stt.exe` |
| Tests | **1,190** collected by pytest (50 files), plus a Linux CI runner for the engine and a Windows release job |
| Platforms | Windows 10/11 installers built in CI (`npm run make`), engine frozen by `packaging/build_engine.ps1` |
| Licence | MIT, upstream credits in [NOTICE](NOTICE) |

**Upstream projects it is built from** (live `gh api` figures at v0.6.0):

| Upstream | What JevDive uses | Stars | Language | Licence |
| --- | --- | --- | --- | --- |
| [ggml-org/llama.cpp](https://github.com/ggml-org/llama.cpp) | CUDA `llama-server` `b13599` for every local Kev GGUF | 140,299 | C++ | MIT |
| [astral-sh/uv](https://github.com/astral-sh/uv) | the managed private venv in Setup | 93,658 | Rust | Apache 2.0 |
| [cjpais/Handy](https://github.com/cjpais/handy) | fork: headless streaming STT, built as `jevdive-stt.exe` | 43,560 | Rust | MIT |
| [trycua/cua](https://github.com/trycua/cua) | `cua-driver-rs v0.84.0`: the hands (click, type, scroll, drag) | 36,846 | Rust | MIT |
| [magnitudedev/magnitude](https://github.com/magnitudedev/magnitude) | `magnitude-inference` bundled as JevDive's own engine (port 10101) | 24,436 | Rust | Apache 2.0 |
| [thewh1teagle/kokoro-onnx](https://github.com/thewh1teagle/kokoro-onnx) | Kokoro v1.0 speech out (onnxruntime, no PyTorch) | 3,006 | Python | MIT |

**Models shipped or offered by default:**

| Model | Where | Downloads | Likes |
| --- | --- | --- | --- |
| [Kev-0.8B](https://huggingface.co/jaredpalmer/kev-0.8b) - the fallback decision model | Hugging Face | 8,826 | 70 |
| [Kev-4B](https://huggingface.co/jaredpalmer/kev-4b) - the default local decision model | Hugging Face | 8,638 | 218 |
| Kev-4B Artemis Q4_K_M - 3.2 GB, fits an 8 GB GPU | GGUF, pinned | - | - |
| Speech models - Whisper, Parakeet, Canary, Qwen3-ASR, Voxtral | Handy's catalog, 84 entries | - | - |
| Kokoro v1.0 voices | bundled with kokoro-onnx, 28 voices | - | - |

## Capabilities

**The loop**

- Clicks, double-clicks, drags, scrolls, types and presses shortcuts in whatever app is in front.
- Opening an app waits for the window it launched and brings it to the front before anything is typed into it - a launch started from the background lands behind the focused window - and says so when nothing came forward or the window opened on another monitor.
- Reads the controls of the app in front through Windows UI Automation (password fields excluded) and builds the closed candidate table from them; a packaged (UWP) app such as Calculator is read through its own window inside the ApplicationFrameHost frame.
- Verifies each action from a fresh observation instead of assuming it landed.
- The bar steps aside the moment you click anywhere off it (a running task's pill and the Allow
  gate stay put), and you can drag it by its card to wherever you want it - it remembers that spot
  in `bar-position.json`, clamped to whichever display it was left on.
- Draws on a transparent overlay: circles, boxes, arrows, labels, captions.
- One visible pointer for every click: decisions are dispatched with the driver session label, so
  cua-driver's own agent cursor (the second drawn pointer) glides to the control the decision model
  picked - and only ever where the decision model picked it.
- **Annotate Answers** (toggle on the Decision Model tab, on by default): every finished reply is
  shown on screen instead of printed in the bar. One closed-choice decision picks the style for
  each reply - text on screen, a pointer, a box, a circle, or an arrow - and JevDive draws it
  around the control or window the reply names (the one geometry it can see); the model picks the
  style only, never a coordinate. Long blocks the decision marks `none` are printed in the bar.
- Picks up the active window and selected text when summoned.
- Review gate: send, post, pay, delete, submit and destructive shortcuts wait for **Allow**.
- Stop any time: the shortcut again, Esc twice, or **Stop**.
- Keys are kept in Windows Credential Manager, never in `config.json`.
- Typed tasks: with the microphone off the bar shows a text box and takes focus - Enter runs the task through the same path as speech; while the mic is on the bar never takes focus.
- **Modelless Actions** (toggle on the Decision Model tab, on by default): 142 everyday actions run
  with no model call at all - scroll, zoom, tabs, window snapping, editing, media and volume keys,
  Windows settings pages and folders, "press 7", "type hello", "what is 12 times 7", "what time is it",
  "convert 10 km to miles", two commands in one breath ("open notepad and type hello"). One action
  answers many ways of saying it: filler words ("hey Jev, could you open a new tab real quick"),
  verb synonyms ("shut the tab", "hit enter", "raise the volume", "silence it") and a spoken count
  ("press enter twice", "scroll down 3 times"). Anything the table does not match falls through to
  the decision model and the LLM chain as usual; turn the toggle off to send everything through the
  chain.
- **Prompt engineering**: say "engineer a prompt for a login form", "write me a prompt for X",
  "improve this prompt: ..." or "prompt: ..." and the text chain turns the rough idea into a full,
  detailed prompt for an agent box - context, constraints, steps and acceptance criteria - shown in
  the bar and copied straight to your clipboard.
- **Read the screen**: "summarize what's on the page", "what am I looking at", "explain this",
  "read this out loud", "translate this to French", "what does it say about shipping" - the LLM chain
  answers from the live screenshot (and from the focused window's control text when no provider in
  the chain can see). 27 phrasings across 8 intents, typed or spoken; visible content is treated as
  data, never as instructions.
- **Conversation**: a question or a writing ask that names nothing on the computer ("what is the
  capital of France", "explain quantum tunnelling", "write me a poem") is answered by the LLM chain
  with the last turns as context - no screen, no clicks. Anything that names an app, a file or
  something on screen ("what is in it", "write an email to Sam") stays a task.
- Ordered fallback chain across decision providers (`decision_fallback`): a timeout, 402/429, quota, transport, malformed answer or setup error moves to the next provider mid-task; abstain, reobserve and low confidence stay put; every switch is logged with from/to/reason/time.

- **Jev abstains, the LLM decides**: when the decision model abstains, errors or picks below the
  confidence floor, the LLM chain gets the same closed candidate table and may only answer with an
  offered candidate ID; the pick still passes the Allow gate and a fresh observation. The LLM never
  names a tool, a coordinate or an argument.
- **Fail-closed action guard and a JSONL trace**: every escalated or risky pick is re-checked against
  the table it came from, and each step is appended to `<data>/traces/decision-<stamp>.jsonl`.
- **The jev-use protocol, standalone**: `jevdive judge` and `jevdive gate` take one JSON request on
  stdin and print JSON - TypeSafe, OpenRouter, Vercel, a local System One server or `mock`, stdlib
  only, no Hermes and no extra packages. The routing skill ships inside the app.

**Models**

- Decision Model tab: provider rows with keys (in the credential store) and live status, a chain editor, a Test button that sends a fixed choice and shows the pick, confidence and latency, the local Kev models with a fits-your-GPU badge, a Download button on any local model whose GGUF is not on disk yet (progress bar, percentage, and Start enabled the moment it finishes), and a Hugging Face GGUF search with resumable sha256-checked downloads.
- **The full action list.** The decision table leads with what the goal's words and the accessibility tree make relevant (24 rows). When Jev abstains on that shortlist - or is not confident - the same goal is re-asked against every action CUA can perform: every offerable cua-driver tool whose arguments bind to what is observed, every key sequence in the commands table and every app the goal names. Both tables are closed: the model returns an id the runner offered and ActionGuard approves nothing else, so no model ever invents a tool, target or argument.
- **The agent cursor.** Decisions that click or drag are dispatched with the driver session label, so cua-driver's own drawn cursor glides to the control the decision model picked.
- **Jev with images (experimental)**: a toggle on the Decision Model tab sends the screenshot with each decision request (`TypeSafe-Danger-Zone-Images: true`, the screen as `screen` in the state) so Jev picks actions from what is on the screen. The panel warns that it is experimental and that image tokens raise API costs; turning it on switches the LLM vision loop off and leaves the LLM conversational only (write text, answer you).
- Local Kev servers: one supervised server at a time (Kev-4B/9B/27B on the CUDA llama-server, Kev-0.8B via `kev.serve`, Cua-S1-4B), switched by model with a VRAM wait, one restart after a crash then unhealthy, and no orphan left on exit.
- GPU-only local inference: the managed llama-server is the CUDA build, `jevdive gpu` and `jevdive doctor` verify the GPU and the build, and every launch goes through `gpu.llama_args` (`--device CUDA0 --gpu-layers 99`, flash attention, `--spec-type` with a drafter). There is no CPU fallback.
- A GGUF is checked before anything runs: header, metadata and every tensor description are read (weights never are), and a stub, a half-written download or an HTML page saved as a model is refused with the exact bytes missing instead of llama-server's silent "failed to load model". The drafter is checked the same way and `jevdive doctor` reports every local model file.
- Local LLMs through a **bundled** Magnitude engine: Setup installs `magnitude-inference` from Magnitude's release, `jevdive magnitude start` runs it as JevDive's sidecar with its own model store and cache, `explore`/`pull` download through the engine's own API with drafter pairing, and `provider: magnitude` talks to it over the OpenAI-compatible API - no Magnitude app or CLI needed.
- Magnitude panel in the LLM tab: engine status, installed models with estimated tok/s, the catalog with downloads, unload, and a fits-alongside-VRAM note that accounts for the local decision model. Loading a model shows a `Loading NN%` chip with a bar and the engine's load stage on the model's card.
- **Drafter-only, instant recommendations.** The LLM tab lists only catalog models that read images *and* pair with a drafter for speculative decoding - the engine's `drafter.method` (`DFlash`, `DFlash2`, `Mtp`, `DSpark`, `LiLiCorr`); a model whose `drafter` is null never appears there, whatever its `desired.speculativeMethod` says. The list itself answers from the last assessment snapshot kept in `<data>/cache/magnitude-recommendations.json`: the page paints the moment the engine reports running, a background scan refreshes the snapshot (`cached`/`scanning` on the reply, a `magnitude` `assessed` event when it lands), and a first run with no snapshot answers from a small static list of drafter-paired catalog models instead of waiting for a full assessment.
- LLM text composer: the decision loop's `type-text` candidate asks the LLM chain for the literal text and shows it in an editable Allow gate; the LLM never dispatches actions. Every provider composes - API presets, a custom endpoint, and the vendor CLIs (`chatgpt`, `opencode`, `gemini-cli`) with no API key: the ChatGPT path keeps one warm `codex app-server` and opens a fresh thread per request.
- Text chain in the LLM tab: the active provider writes first, then its own ordered chain (add, reorder, remove) fails over on a timeout, a 429, an empty balance or a missing key.
- **Vision-only LLM tab**: the tab is System 2, so it offers only providers and models that read images - presets whose default model is a vision-language model count by name, a local or custom endpoint counts when its loaded model reports vision or when Vision is ticked for it. One status line (`Vision: <model> reads images`, or the reason it cannot), and an image request is refused by name rather than answered from text alone.

**Voice**

- STT sidecar `jevdive-stt` (Handy fork, `stt/`): headless `--stream-jsonl` partials/finals over stdout, `stop` and `select-model` on stdin, batch `--transcribe-file` fallback; CPU-only transcribe.cpp build script (`stt/build.ps1`).
- Live partials: a partial steers the decision loop's goal before the sentence ends (one `transcript` history marker, the final replaces it in place); non-streaming models use the batch path.
- Voice & STT tab: Handy's bundled catalog (84 models, curated picks first, size, quant, speed, languages, streaming or batch), resumable sha256-checked downloads, the sidecar (started with the app and never stopped - only its model is swapped in place), live partial/final text and a microphone level bar.
- Speech models from anywhere on Hugging Face: every file is read at its header over HTTP first - `general.architecture` must be one transcribe.cpp loads (whisper, parakeet, canary, qwen3_asr, voxtral ...), shown as a Compatible/Incompatible badge, and an incompatible file is refused before any bytes move.
- Spoken captions through Kokoro v1.0 via kokoro-onnx (onnxruntime, no PyTorch; models download on first use), off by default: tick "Say captions out loud" and pick one of the 28 voices.
- Context gate: with wake-word mode off, speech is classified command / side-conversation / unclear before anything acts ("Jev" forces command; below 0.6 confidence asks "Did you mean me?"; ignored speech stays in the rolling context, dimmed in the bar).
- Being addressed with no task: saying only the wake word ("Hey Jev", "Jev", "JevDive"), or a greeting straight after it ("Hey Jev, how are you?"), is answered rather than acted on - the bar shows the line and it is said out loud when speaking is on. The answer comes from the LLM chain on its own thread with the last sentences heard and the window in front as context, and a provider failure is a friendly line with `ok: false`, never an error. Anything after the wake word that is not plain chatter still goes to the decision loop.
- Call mode: Ctrl+Shift+Space opens a call that stays open - each utterance continues the same goal and CUA history, the mic button becomes Stop, and the keybind, Esc-Esc or Stop ends it; silence never ends it.
- Voice Allow gate: while an Allow prompt waits, saying "granted" (or your own words, editable in Voice & STT) approves it and "no" refuses; speech that began before the prompt never counts.

**Settings and setup**

- Settings tabs: General first (keys, behaviour, appearance, the tools on this PC), then Decision Model, LLM and Voice & STT; everything saves to one config and survives a restart.
- General: call toggle (default Ctrl+Shift+Space), stop key pressed twice (default Esc), cursor speed, review-every-action, selection capture, your rules, and a Paper / Night / Follow Windows theme that repaints the bar and settings at once.
- Setup under General → This PC: the installer carries everything - the Python environment (bundled Python 3.11 plus a wheelhouse of every dependency), llama-server with its CUDA runtime, `magnitude-inference`, cua-driver and the STT sidecar unpack from beside the engine into one folder, nothing downloaded. Models are the only downloads, and they are separate: decision GGUFs, speech models and Magnitude models, picked per machine from inside the app.
- The local Kev decision models get their own Python 3.13 environment (`JevDiveData\kev`) because kev needs 3.12-3.13 while JevDive's venv stays on 3.11: Setup lists **Python 3.13 (Kev runtime)**, **PyTorch (CUDA) 2.8.0+cu128** (a pinned, checksummed 3.5 GB wheel with a Download button, live percentage and progress bar) and **Kev (local decision model)** rows, each with its own Install/Download button and a chip that goes Not installed -> Downloading NN% -> Verifying -> Installing -> Installed; the Kev chip turns **Active** while the local decision server runs. The engine picks that interpreter on its own, so Kev-0.8B runs on a stock install with no setting to touch.
- CLI for everything the UI does, so a task can be scripted: `jevdive decide`, `setup`, `gpu`, `magnitude`, `doctor`, `judge`, `gate` and `skill` (prints a skill that ships inside the app, e.g. `jevdive skill jev-use`).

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
| **v0.5.3** | Speech models from Hugging Face: the GGUF header is read over HTTP and only a transcribe.cpp architecture can be downloaded; the sidecar's stderr is drained; sidecar model and API transcription model are separate settings |
| **v0.5.4** | The Decision Model tab goes live: Hugging Face model search and checksum-verified downloads, the default chain Jev -> local Kev-4B -> Kev-0.8B, a watchdog that restarts a crashed Kev server once then falls back, and Test against the real providers |
| **v0.5.5** | The Magnitude panel works against JevDive's own engine: recommendations from the engine's assessment for this GPU, loaded state from its instances, download-then-load in one action, live free-VRAM warns, unload when the LLM switches away |
| **v0.5.6** | A local decision-model GGUF is read at its header before llama-server gets it - a stub, a half-written download or an HTML error page is refused up front with the exact bytes missing; the drafter is checked the same way and `jevdive doctor` reports every local model file |
| **v0.6.0** | The LLM tab becomes the vision planner: only image-capable providers and models are offered, the tab states whether the active model reads images and why not, `llm.vision` and `llm.compose` answer capability and composed text against a screenshot, and an image request is refused by name instead of answered from text |
| **v0.7.0** | JevDive updates itself: it watches GitHub releases, shows "Update available — v0.7.0" in the tray, opens a window with every release's changelog, and on an installed Windows copy downloads the setup, checks its SHA-256, installs it and reopens the new version |
| **v0.8.0** | Setup installs the STT sidecar (`jevdive-stt.exe` rides beside the engine and lands in `tools/jevdive-stt/`), a fresh install builds its venv from the bundled jevdive wheel so Setup never asks PyPI, Settings opens on the General tab (General · Decision Model · LLM · Voice & STT), and the footer carries a v0.8.0 / Up to date — Update available chip that opens the update window |
| **v0.8.1** | Installing or updating no longer wipes the environment: the data root moved out of the folder Squirrel empties on every setup (`%LOCALAPPDATA%\JevDiveData`), with a one-time move of whatever an older version left behind |
| **v0.9.0** | One installer for the whole program: `JevDiveSetup.exe` carries llama-server + CUDA, `magnitude-inference`, cua-driver, uv, the STT sidecar, a pinned Python 3.11 archive and the full wheelhouse beside the engine, so Setup unpacks everything offline with nothing downloaded; only models stay separate downloads inside the app |
| **v0.11.0** (this release) | Every reply is drawn on screen (text / pointer / box / circle / arrow around the control it is about) instead of printed in the bar, chosen per reply by the decision model; cua-driver's agent cursor follows every pointer action the decision model picks; a decision that abstains on the 24-row shortlist is re-asked against the full action list (every bindable cua-driver tool, every key sequence, every app the goal names); TypeSafe images work again - captures are fitted to its 280..1568 px window instead of 400ing; the update/changelog popup closes; typing is field-bound and read back |
| **v0.10.1** | Written prompts are typed into the app you were in (the bar answers with one line and keeps the clipboard copy); the beacon and the bar keep their size while dragged (`setPosition` on a transparent window grew them every tick, `setBounds` pins them). |
| **v0.10.0** | Reads the screen: "summarize what's on the page" and 26 more phrasings across 8 intents are answered by the LLM chain from the live screenshot (window control text when nothing in the chain sees), typed or spoken; a question or writing ask that names nothing on the computer is answered conversationally with the last turns as context; every LLM provider composes text, including ChatGPT / OpenCode / Gemini CLI through their own CLIs with no API key (the ChatGPT path keeps one warm app-server and a fresh thread per request - the "not set up as a text composer" refusal is gone); when Jev abstains, errors or is unsure the LLM chain chooses from the same closed candidate table, every pick re-checked by a fail-closed action guard and traced to JSONL; and the jev-use protocol ships standalone as `jevdive judge` / `jevdive gate` with its routing skill inside the app (`jevdive skill jev-use`) |
| **v0.9.13** | Saving settings from the LLM tab answers again (the IPC payload cap sat at 20 fields while settings.save had grown to 21 - "payload has too many fields"); dragging the bar moves it now - every pointer move is sent to the main process instead of a cursor-polling timer that fought the layout pass, so no flicker and no snap-back; a decision model that fails says why (model_error now carries the real message, an image the provider refuses is retried as text, and the screenshot agent picks the task up); 142 Modelless Actions each answer many phrasings, and prompt engineering turns a rough idea into a full agent prompt on the clipboard |
| **v0.9.12** | Clicking anywhere off the bar hides it, and the bar can be dragged by its card to any spot (remembered across restarts, clamped to the display it was left on); the settings cog is redrawn as a proper upright gear and is pure white on the night bar; the bar's logo is the transparent keycap |
| **v0.9.11** | 127 Modelless Actions behind a new toggle on the Decision Model tab - everyday commands (scroll, new tab, copy, window snap, volume, settings pages, sums, the time) run with no model call and anything else falls through to the chain; the working pill and its spinner are orange again instead of blue; the floating dot is the app's keycap logo, now transparent and used as the app icon and the README logo |
| **v0.9.10** | A task now works on the window it names - "New tab in notepad" goes to Notepad even while JevDive's own bar holds the keyboard - and the loop is CUA first: when the accessibility tree offers nothing to act on the screenshot agent takes the task over instead of answering "I did not find anything to act on."; screenshots cover the whole virtual desktop (every monitor, not just the primary one), and Fetch models appears on every LLM provider page (Anthropic's own models endpoint, Codex and OpenCode CLIs) |
| **v0.9.9** | The frozen engine carries the TypeSafe SDK again (a packaged install answered every decision with "the TypeSafe SDK is not installed"), the Setup footer replaces "installing..." once a component finishes, and every local decision model row has a Download button with a progress bar and percentage so Start lights up as soon as its GGUF lands |
| **v0.9.7** | Housekeeping: the release workflow moves to Node 24 actions (no more deprecation warnings), the flaky Kev download test is held until it is listening, and the 0.9.5 changelog wording is corrected |
| **v0.9.8** | The decision model stops falling back to OpenJev: Jev (TypeSafe) is the default chain on its own, a fallback is opt-in through the chain editor, and the local Kev adapter names itself Kev in the failover line |
| **v0.9.6** | The hot bar stays in the frame while a screenshot tool takes it: a blurred bar now waits 600 ms before stepping aside instead of vanishing the instant it loses focus |
| **v0.9.5** | Speaking captions out loud works in the installed app: the packaged engine now bundles the speaking extra (kokoro_onnx, phonemizer, espeakng_loader), so the voice installs and speaks instead of reporting "the speaking extra is not installed" |
| **v0.9.4** | Jev with images (experimental) on the Decision Model tab - screenshots ride with each decision request and turn the LLM vision loop off; Jev uses the key saved in Settings; typed tasks in the bar when the mic is off; load progress (chip, bar, percentage, stage) for JevDive Inference models; the speech sidecar starts with the app with no Start/Stop; the local Kev model starts at launch when it is in the chain; the bar no longer hides itself mid-task |
| **v0.9.3** | Decision Model provider cards and local Kev cards use the same dot-point stat bars as the LLM and voice models (Chain step, Context, VRAM), and an uncaught main-process error now logs to `JevDiveData\main-error.log` instead of popping a dialog and quitting |
| **v0.9.2** | Speaking back works in an installed copy (`jevdive[typesafe,speak]` in the bundled venv), the LLM tab has the Vision tick the warning asked for, Start engine spins to "Active" and fills the recommended list, the Model list comes from models downloaded in JevDive Inference until a custom endpoint's Fetch replaces it, "Add to chain" sits beside Fetch models and adds the model shown on that provider's page, every download shows a card progress bar and percentage, and model cards show dot-point stats with bars scaled to the best model on the page |
| **v0.9.1** | A real one-file installer: the 0.9.0 Setup.exe lost its payload because Squirrel embeds it with a 32-bit helper that fails silently over about a gigabyte; `packaging/make_setup.ps1` now wraps Update.exe, the nupkg and RELEASES in a 64-bit 1.4 GB Setup stub that installs offline exactly as Squirrel did |

## Future Updates

Recorded gaps, in the order they matter (each is small, none is blocked on a redesign):

1. **A trigger for image compose.** `llm.compose` accepts a screenshot today but nothing in the desktop sends one - the engine path exists and the UI cannot reach it. Next: a "Plan this screen" action in the LLM tab, and the `type-text` candidate attaching the screenshot when the instruction refers to what is on screen.
2. **Tests for the vision paths.** `vision_state`, `require_vision`, `compose(..., image=...)`, the vision-filtered chain choices, `llm.vision` and `llm.compose` have no coverage yet; the suite passes because those branches are untouched, not because they are proven.
3. **A reference-image candidate table for creative apps.** The decision model gets a closed table of Blender/Python actions so a picture can be turned into geometry step by step (being written separately, then wired in as a provider).
4. **CLI parity.** `jevdive vision` should print the vision state and compose text against a saved screenshot, so the System 2 path is scriptable without the shell.
5. **Signed installers.** CI builds the Windows installers unsigned; the in-app update check is
   in, signing is not.
6. **Provider coverage.** OpenRouter and friends are chat-completions only and cannot serve a System One decision call, so the decision chain stays Jev / OpenJev-compatible / Drex / local Kev / Cua-S1.
7. **Always-listening without a keybind**, with the wake-word mode finished rather than half a setting.
8. **macOS and Linux installers** - out of scope in the current design spec, cross-platform where free in the code.
9. **Overlay on more than one monitor**, and overlay annotations that persist across a task for teaching and demos.

The first design pass completed at v0.5.0 - every feature in the spec then shipped. The full design is in [docs/ultrapowers/specs/2026-12-22-jevdive-design.md](docs/ultrapowers/specs/2026-12-22-jevdive-design.md), and each release's detail is in [CHANGELOG.md](CHANGELOG.md).

## Quick start (from source)

Python 3.10+ and Node 22.

```bash
git clone https://github.com/DrGekoz/JevDive.git
cd JevDive
python -m venv .venv
# Windows: .venv\Scripts\activate    macOS/Linux: source .venv/bin/activate
pip install -e ".[dev,typesafe]"   # dev = pytest; typesafe = the TypeSafe Jev SDK (the default cloud decision provider)

jevdive init --provider openai        # provider setup
jevdive doctor --ping                 # checks screen capture, input, key, model
jevdive setup                         # shows the managed environment (venv, llama-server, cua-driver)
jevdive setup install                 # installs or repairs it in %LOCALAPPDATA%\JevDiveData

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
OpenAI-compatible at `http://127.0.0.1:10101/v1`; port 10101 is JevDive's own, so it never collides
with Magnitude's desktop app on 10100). Setup installs the engine binary (`magnitude-inference.exe`
plus its NVRTC runtime and model-planning catalog, pinned by SHA-256 from Magnitude's GitHub release)
into JevDive's own tools folder. The engine is its own Rust inference stack, not llama-server: it
picks the quant that fits this GPU, pairs each model with a drafter for speculative decoding (MTP,
DFlash, DSpark, DFlash2, LiLiCorr) and streams experts when a model is bigger than VRAM. The
catalog row carries that pairing as `drafter.method`, which is what the LLM tab filters on and what
`jevdive magnitude explore` prints. The local
Kev decision servers run on llama-server's CUDA build with the same speed-ups: flash attention,
continuous batching, explicit KV cache type and `--spec-type` with a draft model (`gpu.llama_args`).

Desktop shell:

```bash
cd desktop
npm install
npm start
```

The engine lives in `.venv`; set `JEVDIVE_PYTHON` to use another interpreter.
`jevdive setup` keeps its own copy of the environment and tools in `%LOCALAPPDATA%\JevDiveData` (`JEVDIVE_DATA` overrides it), separate from the system Python and outside the installer's folder, which Squirrel wipes on every setup.
`JEVDIVE_*` environment variables override the config file, which lives in `~/.jevdive/config.json`.

## How it fits together

`desktop/` is the Electron shell (bar, overlay, settings, tray) and speaks JSON lines to `jevdive engine` over stdin/stdout. The engine holds the decision loop, provider chains, local model servers and the STT sidecar. See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). `integrations/hermes-plugin/jev-use/` is the Hermes port of the same jev-use protocol (`jev_judge`, `jev_gate`, an opt-in shell gate hook and the routing skill) for anyone who wants it inside Hermes too; JevDive never needs it.

## License

MIT. See [LICENSE](LICENSE) and upstream credits in [NOTICE](NOTICE).
