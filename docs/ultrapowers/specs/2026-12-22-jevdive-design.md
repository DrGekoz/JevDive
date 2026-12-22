# JevDive - design spec

Date: 2026-12-22
Status: draft for approval
Builds on: Handy (MIT, cjpais/handy), cua-driver + jev-use example (trycua/cua), Kev (jaredpalmer/kev), llama.cpp

## Problem Statement

Today three things work separately on Joe's machine: a polished Electron desktop agent driven by a vision LLM (screenshots, clicks, overlays, hotkeys, safety review), Handy is a private streaming speech-to-text app with swappable models, and the cua-driver `jev-use` example drives a real desktop from a System One *decision model* (Jev, Kev, Drex, Cua-S1) with a visible cursor. Joe wants one product - JevDive - where the decision model drives computer use through cua-driver, voice streams straight into it, an LLM only composes text to type, and the whole thing stays "on a call" across many utterances.

## Solution

Local LLM inference runs on Magnitude (Apache 2.0, already installed on this machine, service at 127.0.0.1:10100, OpenAI-compatible at `/inference/v1`), not llama.cpp: it recommends models from real hardware profiling, estimates tok/s, and pairs each model with its drafter. Spoken replies use Kokoro TTS (off by default, model chosen in the Voice & STT tab), replacing PocketTTS.

JevDive is an Electron UI + Python engine. The engine gains a decision-model loop (vendored from the jev-use example) that talks to cua-driver, a provider chain with ordered fallback (cloud Jev -> local Kev-4B -> local Kev-0.8B by default), an LLM text-composer used only by the decision model, and - from v0.3 - a forked Handy Rust sidecar (`jevdive-stt.exe`) that streams partial transcripts. Settings split into Decision Model, LLM, Voice & STT and General, each with its own inline model downloader and Hugging Face browser. A call is one continuous session: Ctrl+Shift+Space starts it, every utterance steers the same goal, and the same key (or Esc-Esc, or the Stop button) ends it.

## User Stories

### Rebrand and packaging
1. As a user, I want the app to be called JevDive everywhere (window titles, tray, bar, installer, settings, site), so that the branding is consistent everywhere.
2. As a user, I want the config to live in `~/.jevdive/config.json`, so that no other config is touched.
3. As a user, I want the repo public at github.com/DrGekoz/JevDive at tag v0.1.0, so that the project has real version control from day one.
4. As a user, I want LICENSE (MIT) and a NOTICE crediting every upstream project, so that credit is given.
4a. As a user, I want the README to open with "Built on top of" and links to every repo used - Handy, cua (cua-driver + jev-use), Kev, llama.cpp, Magnitude, Hugging Face (huggingface_hub / HuggingFaceModelDownloader), Kokoro TTS - each with its licence, so that credit is given up front.
5. As a user, I want the JevDive logo, tray icon and wordmark to replace the default ones, so that the branding is complete.
6. As a user, I want the site/ folder rebranded to JevDive and published to GitHub Pages, so that the public site matches the app.
7. As a user, I want the existing dark-glass layout and palette kept, so that the polish already there is not lost.
8. As a user, I want a Windows installer (Forge) built for v0.1.0, so that I can install it like any app.

### Decision Model tab
9. As a user, I want a "Decision Model" tab listing only System One providers - TypeSafe Jev, OpenJev-compatible endpoint, nace.ai Drex, local Kev models, Cua-S1-4B - so that I cannot pick something that cannot drive the CUA loop.
10. As a user, I want to enter the TypeSafe Jev API key once, stored in Windows Credential Manager, so that keys never sit in config files.
11. As a user, I want to paste an OpenJev-compatible base URL (and optional key), so that I can point at any `/v1/systemone` server.
12. As a user, I want a nace.ai Drex row with its own API key field, so that Drex works as a provider.
13. As a user, I want a local Kev section (0.5B, 0.6B, 0.8B, 4B, 8B, 9B, 27B and the Artemis GGUF quants) with a "fits your GPU" VRAM badge, so that I know what will run on this machine.
14. As a user, I want a Hugging Face search box in the tab that searches GGUF repos and shows size, quant, architecture and capability flags before download, so that I can download any compatible decision model.
15. As a user, I want downloads with resume and sha256 verification, so that a dropped connection or a bad file never gets used.
16. As a user, I want to see download progress in the tab, so that I know it is working.
17. As a user, I want JevDive to start and stop the local server for the selected model itself (llama-server for GGUF, kev.serve for Kev-0.8B, cua-s1 for S1) on a managed port, so that I never run a server by hand.
18. As a user, I want the app to stop the previous local server when I switch model, so that VRAM is freed.
19. As a user, I want a "Test" button that sends a fixed choice request and shows the selected candidate, confidence and latency, so that I can verify a provider before a call.
20. As a user, I want the model picker to show each provider's status (reachable, missing key, server starting, out of credits), so that failures are visible.

### Fallback chain
21. As a user, I want to set an ordered fallback chain of decision providers, so that Jev -> Kev-4B -> Kev-0.8B is just the default.
22. As a user, I want to reorder the chain by drag or arrows, so that ordering is quick.
23. As a user, I want the default chain to be TypeSafe Jev -> local Kev-4B (GGUF) -> Kev-0.8B (python server), so that it works out of the box once keys/models exist.
24. As a user, I want a mid-task provider error, 402/429, timeout, credit exhaustion or malformed response to move to the next provider and carry the task on, so that I do not lose my session.
25. As a user, I want an `abstain` or `reobserve` decision to stay on the current provider (not fail over), so that a model's considered refusal is respected.
26. As a user, I want the bar to show which provider is currently answering, so that I can see when a fallback happened.
27. As a user, I want a log of provider switches (from, to, reason, time) in the app, so that I can diagnose quota problems.
28. As a user, I want the same fallback chain behaviour for the LLM tab, so that LLM text composition fails over too.

### Decision loop and cua-driver
29. As a user, I want the decision loop to observe through cua-driver, build a closed candidate table, ask the decision model to choose, dispatch only the chosen candidate through cua-driver, and verify the result from a fresh observation, so that the model never controls the driver directly.
30. As a user, I want the cua-driver cursor emulation on screen while it works, so that I can watch where it is about to act.
31. As a user, I want candidate descriptions never treated as executable conditions, so that a high score cannot authorise a mismatched action.
32. As a user, I want `selected`, `reobserve`, `abstain` and `error` outcomes all handled, so that only a valid selection can dispatch.
33. As a user, I want a minimum score and margin before dispatch, so that low-confidence choices reobserve instead of acting.
34. As a user, I want the observation to include the accessibility tree where available, so that controls can be picked by name not pixels.
35. As a user, I want a capped history in the state, so that the request stays small and fast.
36. As a user, I want the engine to bundle/download the cua-driver binary on first use, so that I do not install it by hand.
37. As a user, I want the driver's own MCP tools used for observation and dispatch, so that the same driver contract is honoured.

### LLM tab (v0.2)
38. As a user, I want an "LLM" tab with the built-in provider presets (OpenAI, Anthropic, Gemini, xAI, Groq, Mistral, Together, OpenRouter, Ollama, LM Studio, Fireworks, DeepInfra, GitHub, NVIDIA) plus custom base URL, so that I can use any OpenAI-compatible model.
39. As a user, I want "Fetch models" to list the endpoint's models, so that I can pick without typing ids.
40. As a user, I want an ordered LLM fallback chain, separate from the decision chain, so that text composition survives a dead provider.
41. As a user, I want the LLM tab to show Magnitude's hardware-based recommendations (model, quant, size, estimated tok/s, context, placement, intelligence, drafter) sorted by estimated tok/s, so that I pick a fast model for this exact machine.
41a. As a user, I want a target of 150 tok/s and above: models under that are marked, and 2B / 4B / 9B options are highlighted as the sweet spot, so that the text composer is near-instant.
41b. As a user, I want a "fits alongside your decision model" badge that subtracts the selected decision model's VRAM (local Kev/S1) from the 8 GB budget and shows estimated tok/s for both models together, so that I do not overcommit VRAM.
41c. As a user, I want Magnitude's drafter installed and switched automatically when I choose a model (auto / none / specific), so that speculative decoding speed-ups are on without flags.
41d. As a user, I want to search Hugging Face models through Magnitude's search with local tok/s estimates per quant, so that any supported GGUF can be tried.
41e. As a user, I want Magnitude installed/updated from the Setup page if it is missing or old, and its service status shown, so that the LLM tab always works.
42. As a user, I want the LLM to be called only to compose text that the decision model then types, so that there is one brain in control and the LLM never clicks.
43. As a user, I want the decision model's candidate for "type text" to carry the intent, and the engine to ask the LLM for the exact text, so that "write a really good prompt about X" produces good text.
44. As a user, I want to see and edit the LLM's composed text before it is typed when the Allow gate is on, so that I can correct it.
45. As a user, I want an LLM tab Hugging Face search/downloader, so that local LLMs are installed the same way.

### Voice & STT tab (v0.3)
46. As a user, I want a "Voice & STT" tab that lists Handy's recommended models first, with Handy's stats (size, speed, languages, streaming capability, compatibility), so that model choice is informed.
47. As a user, I want to download, run and swap STT models from that tab, so that no separate Handy app is needed.
48. As a user, I want a Hugging Face search for any transcribe-cpp compatible GGUF (whisper, parakeet, moonshine_streaming, voxtral_realtime, qwen3_asr, canary, etc.), so that new models can be tried.
49. As a user, I want streaming models to emit partial transcripts while I speak, so that the decision model starts working before I finish the sentence.
50. As a user, I want partials sent to the decision model immediately (no stability wait), so that reaction is instant.
51. As a user, I want a partial to be labelled as partial in the state, so that the model knows the sentence may change.
52. As a user, I want to pick the microphone and see input level, so that I know it hears me.
53. As a user, I want spoken captions/confirmations during a call to use Kokoro TTS, off by default, switched on in Voice & STT, so that replies start almost immediately and nothing is spoken unless I asked for it.
53a. As a user, I want to pick which Kokoro model to download and use (quant/voice set) in the Voice & STT tab, with size shown, so that I trade quality for speed myself.
53b. As a user, I want Kokoro to stream audio chunks so speech starts before the sentence is fully synthesised, so that first-word latency stays low.
54. As a user, I want the STT sidecar to be `jevdive-stt.exe`, a fork of Handy's Rust crate with a headless `--stream-jsonl` mode (mic in; JSON lines of partial/final out), so that real partials are available outside the Tauri app.
55. As a user, I want the sidecar to load the model the tab selected and report load errors, so that a bad model is obvious.
56. As a user, I want the app to fall back to batch transcription (`--transcribe-file`) when the selected model has no streaming, so that non-streaming models still work.

### Call mode (v0.4)
57. As a user, I want Ctrl+Shift+Space to start a call and stay on it, so that I can string multiple tasks together.
58. As a user, I want the same keybind again, Esc-Esc, or the Stop button (which replaces the mic button) to end the call, so that stopping is always one action.
59. As a user, I want each utterance during a call to continue the same CUA goal and history, so that "now click the blue one" refers to what we were doing.
60. As a user, I want to steer a running task by speaking, so that I can correct course without stopping.
61. As a user, I want the bar to show the live partial transcript and the current action while on a call, so that I can see what it heard and what it is doing.
62. As a user, I want the call to end only when I stop it, so that silence never hangs up.

### Safety and Allow gate
63. As a user, I want the review gate kept: send, post, pay, delete, submit, destructive shortcuts and executable launches wait for Allow, even when the decision model chose the action.
64. As a user, I want to say "Allow", "Granted", "Continue", "Go ahead", "Yes", "Do it", "Confirm" or "OK" (plus my custom words) to approve while the prompt is pending, so that I never need to reach for the mouse.
65. As a user, I want a negative word ("No", "Deny", "Stop", "Cancel") to refuse, so that voice covers both answers.
66. As a user, I want the affirmative list editable in settings, so that my phrasing works.
67. As a user, I want the Allow prompt to show a pointer where the click would land, so that I know what I am approving.

### General tab
68. As a user, I want a General tab with keybinds: call toggle (default Ctrl+Shift+Space) and stop (Esc-Esc), both remappable, with no separate "new task" key (I just speak), so that controls match how I talk to it.
69. As a user, I want the other behaviour settings (cursor speed, ask-before-every-action, grab selection, microphone, instructions, forget conversation) kept in General, so that nothing working is lost.
70. As a user, I want a Setup section (in General) that shows and installs the managed environment: Python venv via uv, engine deps, PyTorch CUDA wheels, llama-server, cua-driver, jevdive-stt, with sizes and disk use, so that a fresh machine reaches a working state from inside the app.
71. As a user, I want a theme picker in General, so that the look can change later without a redesign.

### Installer / dependencies
72. As a user, I want the app to create its own venv and install engine deps on demand, so that the system Python is not polluted.
73. As a user, I want PyTorch CUDA wheels downloaded only when a feature needs them, so that the first install stays small.
74. As a user, I want llama-server and cua-driver downloaded as pinned versions with checksum verification, so that builds are reproducible.
75. As a user, I want a clear error and retry when a download fails, so that a broken network does not brick setup.

## Implementation Decisions

### Base and rebrand
- Keep the existing architecture exactly: Electron desktop app (Forge + Vite) speaking JSON lines over stdin/stdout to a Python engine. Package/module `jevdive`, `JEVDIVE_*` env vars, config dir `~/.jevdive`, keychain service name `jevdive`.
- Drop nothing that works: overlays (bar, overlay canvas, beacon), tray, global hotkeys, UIA elements, context grab, safety, secrets, speech, monitor all stay.
- `site/` gets text/logo swaps only (name, links, screenshots to be refreshed after v0.1).
- Version starts at 0.1.0; git history is re-rooted (a single initial commit), attribution via LICENSE + NOTICE.

### Decision loop (vendored from jev-use)
- Vendor the jev-use Python example modules (closed-candidate decision boundary: `choose_decision`, `openjev_model`, `drex_model`, `action_policy`, visual-region parsing, fixture set) into the engine's `decision/` package, preserving their validation semantics: candidate-set completeness, probability mass, argmax, non-finite/out-of-range rejection, the four outcome kinds, and `capture_id` matching.
- New engine seam: `DecisionRunner` owns one task: observe via cua-driver -> build candidates -> ask chain -> validate -> (gate if risky) -> dispatch -> re-observe -> repeat until goal done or stopped. It never parses candidate descriptions for conditions; typed action policies (starting with `ExactRegionTextAction`) authorise the exact action.
- The state document sent to a decision provider contains: goal, capture id, typed visual regions, bounded history (default last 8 steps), and from v0.3 the live transcript (marked partial/final). It never contains tool names, coordinates or screenshot bytes unless the provider explicitly supports images (Drex multimodal) and the user enabled screenshots for that provider.
- cua-driver is launched as an MCP stdio child process by the engine; its binary is resolved from the app data dir (downloaded pinned version), overridable by env.

### Provider chain and fallback
- `DecisionProvider` protocol: `decide(state, question) -> DecisionOutcome` plus `health()` and `describe()`. Implementations: `TypeSafeJev` (official SDK), `OpenJevHttp` (any base URL; also used for nace Drex and local Kev via llama-server/kev.serve), `CuaS1Local` (python adapter).
- `FallbackChain` wraps an ordered list. Failure classes that advance the chain: transport error, HTTP 402/429, quota/credit-exhausted body, timeout, malformed/unparseable response, provider setup error. Non-failing outcomes: `abstain`, `reobserve`, low confidence. Each decision carries `provider_id` and the bar shows it; every switch is logged with reason.
- Chain config is an ordered list of provider ids with per-provider settings; the default order is `typesafe-jev`, `kev-4b-gguf`, `kev-0.8b-python`.
- The same `FallbackChain` type is reused for LLM providers.

### Local model servers
- `LocalServerSupervisor` manages child processes on managed ports (one port per model family, allocated free and recorded in config): llama-server for Kev GGUFs (flags `-c 8192 -ub 4096 -b 4096` on 8 GB cards; `-c 16384` when VRAM allows), `kev.serve` for Kev-0.8B, `cua_s1` for S1.
- Only one local decision server runs at a time; switching stops the previous, waits for VRAM release, then starts the next. Crash -> restart once, then mark provider unhealthy and let the chain fall over.

### LLM text composer
- Reuse the existing OpenAI-compatible client and provider presets for cloud LLM providers. Local LLM inference is Magnitude, not llama.cpp: the engine treats `http://127.0.0.1:10100/inference/v1` as an OpenAI-compatible provider and drives the CLI (`magnitude status`, `models recommend --json`, `models search --json`, `models pull <id> --drafter auto`, `models load`, `models stop`, `models drafter`, `hardware`, `memory show`) for recommendations, downloads, drafters and lifecycle.
- Recommendation ranking: `models recommend --json`, filter to text-composer sizes (2B / 4B / 9B highlighted), sort by estimated tok/s descending, flag anything under the 150 tok/s target, and show placement (Fits in GPU / streams from RAM) and intelligence. VRAM badge = free VRAM (from `hardware`/`memory show`) minus the decision model's measured usage when a local decision model is selected, with an estimated combined tok/s.
- Setup installs or updates the Magnitude CLI when missing/old (`irm https://magnitude.dev/install.ps1`), and reports service state from `magnitude status`.
- New tool exposed to the decision loop: the model selects a `type-text` candidate whose intent is a short description; the engine asks the LLM chain for the literal text (system prompt: "produce only the text to type"), optionally shows it for Allow, then types it through cua-driver. The LLM never dispatches actions.

### Speech output (Kokoro)
- Replace PocketTTS with Kokoro (ONNX runtime, no PyTorch needed for TTS). Off by default; `speak_captions` becomes false by default.
- Voice & STT tab lists Kokoro model files (quant variants) and voices, downloads the chosen one, and the engine synthesises in chunks and plays them as they arrive so first-word latency is low.
- The `speak` extra becomes a Kokoro dependency (kokoro-onnx + sounddevice + numpy); PocketTTS code path removed.

### STT sidecar (v0.3)
- Fork Handy's Rust crate; add `--stream-jsonl`: opens the selected model, reads the default/selected mic, writes JSON lines `{type:"partial"|"final", text, model, t}` to stdout and accepts `stop`/`select-model` on stdin. No Tauri window, no tray. Build as `jevdive-stt.exe` for Windows; keep Handy's VAD and capability probing.
- Non-streaming models use Handy's `--transcribe-file` path per utterance.
- Partial transcripts are pushed into the decision state immediately (user decision) with a `partial: true` marker; the runner may act on them. A final transcript supersedes the partial and is added to history.
- Voice Allow: while an Allow prompt is pending, an STT final matching the affirmative list (built-in + user list) approves; the negative list denies; matching is case-insensitive whole-phrase.

### Call mode (v0.4)
- Session state machine: `idle -> listening -> running -> listening ...` inside one call; `call` ends on the call keybind, Esc-Esc, or the Stop button. Utterances append to the same goal and history; the history cap still applies (oldest summarised or dropped).
- The bar's mic button becomes a Stop button while on a call.

### Settings UI
- Tabs: Decision Model, LLM, Voice & STT, General. Each of the first three carries its own model list/downloader; General holds keybinds, behaviour, themes and Setup.
- Handy's model table stats (size, speed, languages, streaming capability, compatibility) are reproduced for STT rows.
- All model downloads use `huggingface_hub` with `hf_transfer` enabled, resume, and sha256 verification; a download manager in the engine reports progress over the existing JSON-lines protocol.

### Testing
- Engine unit tests at the same public edges the existing suite tests (agent/toolbox/safety/config), plus: decision chain (fake providers, failover matrix for each failure class), decision validation (reuse jev-use fixture goldens), local server supervisor with a stub process, voice-allow matching, session state machine.
- Sidecar protocol tested by piping a WAV through `--stream-jsonl` in a test harness.
- Electron smoke: window opens, settings saves, bar renders.

## Out of Scope
- macOS/Linux installers and sidecar builds (code stays cross-platform where free).
- OpenRouter as a decision provider (it does not serve `/v1/systemone`).
- A second vision-agent brain on the LLM.
- Mobile, accounts, telemetry.
- Rewriting the overlay or safety design.

## Further Notes
- Magnitude 0.3.48 is installed on this box (CLI at %LOCALAPPDATA%/Programs/Magnitude CLI, service Ready on 127.0.0.1:10100, OpenAI-compatible at `/inference/v1`, no `/v1/systemone` route). So llama-server stays only as the System One host for local Kev GGUFs; Magnitude takes over all LLM inference.
- `magnitude models recommend --json` returns `{initializing, models}` with per-quant size, speed (tok/s), context, placement and intelligence, and `models pull` accepts `--drafter auto`; on this 3070 it currently recommends Qwen3.5-4B UD-Q4_K_XL at ~157 tok/s, Gemma 4 12B UD-Q4_K_XL ~77 tok/s.
- OpenRouter lists `typesafe/jev-router` as chat-completions only; a probe of `/api/v1/systemone` returns 401 - not usable for the decision loop.
- Handy's CLI has no headless streaming mode today (only `--transcribe-file`, `--list-models`, `--list-devices`), hence the Rust fork.
- Kev-4B Artemis Q4_K_M abstains on the jev-use live fixture step where Kev-0.8B acts; expect provider-quality differences, not bugs.
- On the 8 GB 3070 a Kev-4B GGUF at `-c 8192` leaves almost no VRAM; the VRAM badge must be conservative.

## Conversational context gate (v0.5.0)

### Problem
In a room or on a call, the microphone hears everything: side conversations, the user talking to another person, background chatter. Today every sentence is treated as a command, so JevDive would act on speech that was never meant for it. We cannot hear tone and volume the way a raw-audio model would, so a text-level gate decides first.

### User Stories
76. As a user, I want a gate to run before any action whenever the mic is listening (call mode or always-listening), unless wake-word mode is on, so that side conversations never trigger actions.
77. As a user, I want the gate to return one of three answers - command for me, side conversation, unclear - from a closed choice, so that its decision is testable.
78. As a user, I want the gate to see the last ~30 s of transcript, the focused app name and window title, the window text (UIA), the current goal and the last few actions, so that "do the same for the other one" reads as a command while chatter about the spreadsheet does not.
79. As a user, I want saying "Jev" or "JevDive" to force a command regardless of the gate's answer, so that addressing it always works.
80. As a user, I want an "unclear" answer to ask aloud "Did you mean me?" and wait up to 10 s for yes/no, then act or drop, so that low-confidence guesses never act on their own.
81. As a user, I want answers to JevDive's own prompts (Allow, "Did you mean me?") to bypass the gate, so that yes/no always reaches the pending question.
82. As a user, I want the gate to run on every utterance even while a task is running, so that a side conversation cannot steer the task.
83. As a user, I want ignored speech kept in the rolling 30 s context (muted in the bar, not shown as commands), so that a later command still has the conversation behind it.
84. As a user, I want the gate to use the same decision chain as the main loop, so that provider fallback applies to it too.
85. As a user, I want a confidence below ~0.6 to count as "unclear", so that the threshold is explicit and adjustable.
86. As a user, I want the gate to be a cheap single choice question, so that it adds little latency per sentence.

### Implementation Decisions
- Gate placement: a separate decision call before DecisionRunner. Its state document holds the rolling transcript window (default 30 s), the focused app name, window title, window text via UI Automation, the current goal and the last N actions. One `choice` question with three candidates: `command`, `side-conversation`, `unclear`. It runs through the same FallbackChain as the main loop, so quota and transport failover apply; a gate provider failure resolves to `unclear` rather than acting.
- Threshold: `probabilities["command"] >= 0.6` -> command; otherwise if the top candidate is `side-conversation` with >= 0.6 -> ignore; else `unclear`. Threshold stored in config.
- Name override: a transcript containing "jev" or "jevdive" (word boundary, case-insensitive) forces `command` without a gate call.
- Bypass: while an Allow prompt or a "Did you mean me?" prompt is pending, the utterance goes straight to that prompt's yes/no matcher and never to the gate.
- Unclear: JevDive speaks "Did you mean me?" (when speech output is on, else shows it in the bar) and waits up to 10 s for a yes/no; timeout drops the utterance. A non-answer in that window is treated as no.
- Side conversation: the utterance is appended to the rolling context with `ignored: true`, shown muted in the bar, and never reaches the DecisionRunner or the task history.
- Wake-word mode (`wake_word: true`) disables the gate; the wake-word match is the gate.
- Gate off switch in Voice & STT for users who do not want it.

### Testing
- Gate decision matrix with a fake decision provider: command / side-conversation / unclear at threshold boundaries.
- Name override bypasses the provider.
- Allow and clarifying-question bypass paths never call the gate.
- Side-conversation text stays in the rolling window and never enters task history.
- Gate provider error -> unclear -> asks, never acts.
