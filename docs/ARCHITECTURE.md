# Architecture

JevDive is a Python engine behind an Electron desktop app. This page explains
how the parts fit together so you can find your way around before changing
anything.

## Goals

1. **The user is always in charge.** Every action can be stopped instantly; the
   user's own mouse wins over the agent's.
2. **Any model.** One OpenAI-compatible client covers hosted and local models.
3. **Fast enough to watch.** Few round trips, small requests.
4. **Easy to change.** Each module has one job and a test at its public edge.

## Modules

```
src/jevdive/
  cli.py        entry point: engine, run, decide, judge, gate, init, doctor, setup
  composer.py   the LLM text chain: literal text, conversation, screen reading
  bridges.py    vendor CLIs (chatgpt, opencode, gemini-cli) as OpenAI-shaped clients
  jevuse.py     the jev-use decision protocol, stdlib only (judge / gate)
  engine.py     `jevdive engine`: JSON lines on stdin/stdout for the desktop app
  config.py     Config dataclass, provider presets, ~/.jevdive/config.json
  secrets.py    API keys in the OS keychain (keyring)
  llm.py        builds OpenAI-compatible clients
  agent.py      the see → think → act loop
  tools.py      tool schemas the model sees, and ToolBox that runs them
  safety.py     which actions need the user's review
  screen.py     capture, downscale, grid, image→screen coordinate mapping
  actions.py    Executor: mouse, keyboard, opening things
  windows.py    top-level windows: the one a launch produced, and bringing it to the front
  monitor.py    call toggle hotkey, stop key pressed twice, "user moved the mouse"
  context.py    active window, selected text, focus handling
  voice.py      microphone recording and speech-to-text
  speech.py     captions said out loud, with the optional speak extra
  parakeet.py   on-device speech-to-text
  elements.py   the controls on screen, through UI Automation
  decision/     the closed-candidate decision loop (vendored from cua jev-use):
                request.py (validate_request, provider_observation), models.py
                (DecisionRequest, choose, the four outcome kinds, MockDecisionModel),
                openjev.py (System One HTTP adapter used for local Kev), native.py +
                native_roles.py (eligible UIA controls, stable IDs, risk phrases),
                action_policy.py + regions.py (capture-bound visual regions),
                driver.py (cua-driver over MCP stdio), runner.py (DecisionRunner),
                escalate.py (System 2 picks from the same table), guard.py (ActionGuard),
                trace.py (JsonlTrace)
  setup.py      managed venv + pinned llama-server (CUDA build + CUDA DLLs) and cua-driver under the app data dir (%LOCALAPPDATA%\\JevDiveData on Windows, outside the Squirrel install folder)
  gpu.py        the GPU-only rule: nvidia-smi detection, CUDA llama-server check, launch arguments
                (--device CUDA0 --gpu-layers 99, flash attention, KV cache type, drafter speculation)
  magnitude.py  the local LLM engine (JevDive's own magnitude-inference on 127.0.0.1:10101/v1 + its API:
                status, models, recommend, drafter pairing)
desktop/src/
  main.ts       windows (bar, overlay, settings, beacon), tray, engine process
  engine.ts     starts `jevdive engine` and speaks its protocol
  ui/           the windows' scripts
```

Dependencies point one way: `engine` → `agent` → `tools` → `actions`/`screen`/`windows`.
`agent` knows nothing about the desktop app, so it runs the same in the
terminal (`jevdive run`) and in tests.

## The loop

```
user text (+ active window, selection, screenshot)
        │
        ▼
 ┌─────────────── Agent.run ───────────────┐
 │ prune old screenshots                   │
 │ model.chat(messages, tools)  ◀──────┐   │
 │   no tool calls → answer, done      │   │
 │   tool calls  → for each:           │   │
 │       safety.needs_review → confirm │   │
 │       ToolBox.call                  │   │
 │   any action? wait to settle,       │   │
 │       attach new screenshot  ───────┘   │
 └─────────────────────────────────────────┘
```

Every tool call gets a `tool` reply, even when the user stops mid-batch;
otherwise the next request would be rejected by the API.

## Launching an app

`open` starts the program through the shell, then waits for the window it
produced (`windows.py`). A launch from a process that is not the foreground one -
the engine the desktop shell started, or `jevdive run` from a console - lands
behind whatever has the keyboard, and the model can only type into what the
screenshot shows. `windows.wait_for_app` diffs the visible top-level windows
against a snapshot taken just before the launch, takes the biggest new one, and
`windows.activate` puts it in front (`ShowWindow` + `AttachThreadInput` +
`SetForegroundWindow`, `SwitchToThisWindow` as the last resort). An app that was
already open only comes forward, and one already in front is recognised by its own
name - the part after the last `" - "` - so `"Notepad++"` never passes for
`"notepad"`. The reply names the window and says whether it is in front; when
nothing came forward, or the window sits on a monitor the screenshot does not
cover, the reply says so and the model is told to
look before typing rather than type into whatever still had the focus. A
screenshot is the whole virtual desktop (`screen.capture` grabs
`sct.monitors[0]`, the union of every monitor, and maps image pixels back through
its `left`/`top` origin), so a window on a second monitor is in the picture too.

A packaged (UWP) app - Calculator, Settings - is hosted in a frame window owned by
`ApplicationFrameHost.exe` while its controls belong to the app's own process.
`elements.flatten` reads one process only, so the frame lists nothing;
`elements.app_window` finds the app's own window (a `Windows.UI.Core.CoreWindow`
child, or the top-level one carrying the frame's title) and `Reader.read` reads it
when the first window answers no controls.

Tool arguments are normalised rather than trusted: `press_keys` takes a chord sent
as a string (`"ctrl+shift+tab"`) as one press instead of pressing six single keys,
a value that is not a list is refused, and a long typed text is shortened in the
description the bar shows (`safety.describe`).

## Coordinates

The model sees a screenshot scaled to `screenshot_max_width` (1280 by default)
and gives coordinates in that image. `Screenshot.to_screen` maps them back:

```
real_x = monitor_left + image_x × scale
```

Some models, such as Qwen3-VL, give positions from 0 to 1000 across the image
whatever they are asked for. For those (`Config.relative_coordinates`) the
prompt and the tools say so, the pixel grid is left out, and `ToolBox` turns the
position into image pixels first. The list of controls uses the same scale.

The engine makes itself per-monitor DPI aware on Windows, so capture (mss)
and input (pyautogui, pynput) use physical pixels. Overlay drawing goes to the
desktop app in screen pixels, and the overlay window maps them to its own.

## Threads

| Thread (engine) | Runs |
| --- | --- |
| Main | reads commands from stdin and dispatches them |
| Agent worker | `Agent.run`; blocking model calls and actions |
| Voice | microphone and transcription |
| pynput keyboard | hotkey and Esc-Esc detection |
| pynput mouse | user-took-the-mouse detection |

Every thread reports to the desktop app by writing one JSON event per line to
stdout. Confirmation blocks the agent worker on a `threading.Event` until the
user allows or denies the step in the bar.

## Decision loop

`DecisionRunner` (decision/runner.py) owns one closed-candidate task on a window:

1. `get_window_state` through cua-driver gives the UIA tree and a snapshot id.
2. `eligible_controls` turns enabled, on-screen, labelled elements into stable IDs
   (`ax:<role_class>:<slug>`), ordered by how many goal words their label shares,
   capped at 24, plus `reobserve` and `abstain`.
3. The request (`cua.jev_choice_request_v2`) carries only the goal, capture id,
   the compact value-free elements, the bounded history (last 8) and candidate
   IDs with descriptions. `validate_request` checks it before anything is sent.
4. A decision model answers with probabilities over exactly those IDs: the mock
   (first action candidate), `OpenJevDecisionModel` posting to a System One
   endpoint (`/v1/systemone`) such as a local Kev-4B llama-server,
   `DrexDecisionModel` (nace.ai, `NACE_API_KEY`, optional screenshot in `images`),
   or `TypeSafeDecisionModel` (the `typesafe_sdk` client, observation as text).
5. `choose` accepts only a unique argmax with unit mass in [0, 1]; `selected`,
   `reobserve`, `abstain` and `error` are the only outcomes, and only `selected`
   can dispatch. A minimum score (0.55) and margin (0.15) are applied after that.
6. Risky labels (delete, send, buy, close...) wait for the Allow gate first.
7. One `click` by `element_token` (background delivery) is dispatched; a fresh
   `get_window_state` then verifies the window changed. Nothing changed, the
   driver refused, or the model abstained all mean no dispatch.

Engine command: `decision.run {goal, pid?, window_id?}` (defaults to the window the
goal names: `Engine._decision_target` asks the OS window list first, so
"New tab in notepad" works on the Notepad window even while JevDive's own bar holds
the keyboard - its window has no controls to act on; with no app named it falls back
to the window the user was in when they summoned JevDive, then the foreground one).
Terminal: `jevdive decide "press Seven" --provider mock|kev|openjev|drex|typesafe [--fallback a,b]`.
Config: `decision_provider`, `decision_fallback`, `decision_base_url`,
`decision_model`, `decision_min_score`, `decision_min_margin`, `decision_max_steps`.

**CUA first, screenshots after.** The closed-candidate loop is the primary path: the
UIA tree is read with `get_window_state` and only its controls are offered. A task
spoken or typed into the bar (`decision.run` with `fallback: "agent"`) whose loop
ends in `abstain` - the tree offered nothing that matches, an empty or occluded
Chromium tree, the wrong window - is handed to the screenshot agent instead of
answering "I did not find anything to act on.": the engine emits
`{"type": "decision", "phase": "vision_fallback"}`, runs the LLM agent
(`_agent_answer`, the same path as a normal task) and reports its answer. A
`decision.run` from the Decision Model tab's Test button passes no fallback and
keeps the abstain answer.

### Fallback chain

`decision/providers.py: build_decision_model(cfg)` returns the single configured
provider, or an ordered `FallbackChain` when `decision_fallback` lists more
(`decision_provider` first, then the list, deduplicated). `FallbackChain.score`
calls the active provider directly and validates its scores with the vendored
`choose`, so:

* a provider failure advances the chain - `classify(error)` maps an `OpenJevError`
  (timeout, HTTP 402 -> `quota`, 429 -> `rate_limit`, 401/403 -> `setup`, other
  HTTP -> `transport`, invalid/oversized response -> `malformed`, bad URL/key ->
  `setup`), a `GpuError`/`MagnitudeError` or a config `ValueError` to `setup`,
  socket timeouts to `timeout`, connection errors to `transport`, and a malformed
  score to `malformed`;
* a valid answer never does - `abstain`, `reobserve` and a low-confidence
  `selected` stay on the current provider, and `OptionLimitError` is re-raised
  (the caller's problem, not the provider's);
* the last provider's error propagates so the runner reports it;
* every switch is a `Switch(at, from_provider, to_provider, reason, detail)`,
  kept in `chain.switches` and passed to `on_switch` (the engine emits
  `decision.provider_switched`, the CLI prints it). The chain stays on the new
  provider for the rest of the task; the goal and history carry over because
  they live in each request.

The default chain is Jev alone: `decision_provider = "typesafe"` and `decision_fallback = ""`
(the extra `typesafe` installs the SDK; Setup installs it with the engine). Nothing is tried
behind the user's back, so a Jev failure surfaces as the failure it was instead of being handed
to a provider that is not running; a fallback is opt-in through the Decision Model tab's chain
editor. When the local Kev server is in the chain its supervisor supplies the last step itself:
a crashed server is restarted once, then `KevSupervisor.check()` starts the small `kev-0.8b`
model (`kev.serve`, no GGUF to download) and only then goes unhealthy - so a chain of Jev ->
local Kev reads Jev -> local Kev-4B -> Kev-0.8B.

## Modelless Actions

`commands.py` is the table of things JevDive does with **no model call at all** - the same
idea as airglide's exact commands (`castor639/airglide`), widened to 142 actions
(`commands.count()` = 132 fixed `Action`s + 10 dynamic kinds).

* One action, many ways of saying it. `_clean` drops the leading filler (`hey Jev, please,
  could you, I want you to, go ahead and, just, quick, ...`), `_canon` drops the trailing
  filler (`please, for me, now, thanks, real quick, ...`) and rewrites verb synonyms to the
  word the table uses (`launch/fire up/start up -> open`, `shut/exit/dismiss -> close`,
  `hit/tap/punch -> press`, `silence -> mute`, `reveal -> show`, `erase/get rid of/remove ->
  delete`, `create -> make`, `maximise -> maximize`, `navigate/head -> go`, `swap -> switch`).
  Synonyms never touch a typed sentence: `_canon` runs after `TYPE_RE`, so "type launch
  codes" still types "launch codes". "display" is deliberately NOT a synonym - "open display
  settings" is a Windows settings page.
* Spoken counts: `_times` matches `press enter twice`, `scroll down 3 times`, `hit 7 twice`
  and repeats the step list that many times (1..20, scroll or key presses only). A count on a
  command with a `type`/`start` step is refused - the sentence goes to the model instead.
* The work `again`/`a little more` repeats is still gated by `_repeatable` (only scrolls and
  the safe AGAIN_PRESSES), so a stray "again" never re-closes a window.

* `ACTIONS`: each entry is `Action(id, phrase, done, steps)` - a stable id (`tab.new`,
  `window.snap.left`, `open.settings.bluetooth`), the sentence regexes that mean it, the
  reply, and the steps. Steps are `("press", keys)`, `("type", text)`, `("scroll", clicks)`
  or `("start", target)`. Groups: zoom (4), scrolling (8), browser navigation (14), tabs (7),
  windows, desktops and task view (21), editing (29), media, sound and screenshot (10),
  Windows settings pages and folders (24).
* Dynamic kinds, counted in `DYNAMIC_ACTIONS`: `key.press` ("press 7", "hit the space bar"),
  `text.type` ("type hello"), `app.open` (`apps.quick_open`), `control.press` (the one
  on-screen control with that name, via `elements.match`), `math.sum` ("what is 84 times 36"
  - a closed arithmetic parser, never `eval`), `math.percent`, `unit.convert`, and the
  answers `answer.time` / `answer.date` / `answer.day`.
* `commands.sequence(text)` splits "open notepad and type hello" on and/then and runs every
  part; if any part is not a modelless action the whole sentence goes to the chain as a task.
* `Engine.quick` (set in `engine.main`) is the single entry point: `apps.quick_open`, then
  `commands.Recall.parse` (which repeats the last action on "again"/"a little more"), then
  the named-control press. `commands.run(command, executor)` runs the steps; `start` uses
  `Executor.start`, which only ever receives the fixed targets in the table.
* **Config `modelless_actions` (default on)** - the **Modelless Actions** toggle in the
  Decision Model tab. Off: `run_task` never calls `quick`, so everything goes to the
  decision model and the LLM chain. On: anything the table does not match falls through to
  the decision loop, then the screenshot agent, exactly as before.

### The cua-driver catalogue: every endpoint, classified once

`decision/catalogue.py` lists all 60 tools the pinned `cua-driver` reports (the
`tools/list` snapshot is in `decision/driver_tools.json`, taken with `mcp --legacy-mcp`),
with a kind (`read`, `input`, `window`, `browser`, `files`, `admin`, `batch`), what the
utterance or observation must supply (`needs`), whether the modelless table may run it, and
whether a decision model may ever pick it. `parity()`/`unknown()` compare a live or snapshot
tool list against the catalogue: a tool the driver gains later has no row, so it is *unknown
and unusable* until it is classified, and `tests/test_decision_catalogue.py` fails on drift.
60 of 60 are classified: 39 offerable, 10 modelless, 21 withheld with a reason.

Withheld from every model (still catalogued, never offered): `run_script`, `run_steps` (a
batch would bypass the per-action guard), `get_config`/`set_config`, session lifecycle
(`start_session`, `end_session`, `get_session`, `list_sessions`), the agent-cursor tools,
`move_cursor`, recording (`start_recording`, `stop_recording`, `get_recording_state`),
`install_extension`, `check_for_update`, `health_report`, `debug_window_info`.

Offerable rows become decision candidates as `cua:<tool>`: the model returns the id, and
JevDive supplies every argument (observation values or a deterministic parse of the
utterance). A row is only offered when all its `needs` can be grounded right now, so
`browser_download` and `browser_set_input_files` never appear unless the user spoke the
directory or files. The same candidate list feeds the first pass, the screenshot re-ask and
the LLM escalation, so escalation never invents a tool the first pass could not have chosen.

The modelless table is gated by the same catalogue: `route.STEP_TOOLS` maps each command
step kind to the capability it stands for (`press -> press_key`, `start -> launch_app`,
`scroll -> scroll`), and `route.target_free` refuses any step whose kind has no row or whose
capability is not `modelless`. A target step (`type`, `paste`, `click`, `fill`, `set`,
`select`) always goes to the decision loop.

### Prompt engineering: the one command that asks the LLM for a prompt

`commands.prompt_request(text)` picks the idea out of `engineer a prompt for X`, `write me a
prompt for X`, `improve this prompt: X`, `prompt: X`, `pe: X`; `run_task` checks it before the
modelless table (it is not gated by `modelless_actions` - it does call the LLM) and hands it
to `Engine.write_prompt(idea)`. That runs `composer.compose(cfg, PROMPT_WRITER, context=idea,
max_tokens=900)`: `PROMPT_WRITER` asks the chain for a single prompt an agent box can execute
(goal, context, constraints, files, steps, acceptance criteria, verification; facts kept,
missing details assumed rather than asked). The prompt is copied to the clipboard with
pyperclip and then typed into the app the request came from: `Engine.type_prompt` refocuses
`context["handle"]` when one of JevDive's own windows holds the keyboard
(`context.jevdive_in_front()`) and runs `Executor.type_text`, so the bar answers with one line
("Prompt typed into Codex and copied to your clipboard.") instead of printing the prompt. If
typing fails the prompt falls back into the bar answer as before. A chain failure answers
"I could not write the prompt: ..." instead of killing the loop.

### Annotated replies: the decision model picks how each answer is shown

`annotate.py` is one closed-choice decision in front of every finished reply. The candidates are
`text` (a caption on screen), `point`, `box`, `circle`, `arrow`, and `none` (draw nothing; print
in the bar). With nothing on screen the reply is about, only `text` and `none` are offered, so a
shape can never be chosen without an anchor. The model picks the style only: `Engine.answer_anchor`
supplies the geometry - the control on screen whose name the reply mentions (longest name wins),
else the window whose title it mentions - and the label is the reply's first sentence cut to 64
characters. The model never supplies a coordinate, a size, a target or a colour.

`Engine.respond(answer)` is the single exit for a reply: it anchors, decides, draws through the
overlay (`JsonOverlay` -> overlay `annotate`/`point`/`say` events) and emits
`{"type": "finished", "answer": ..., "annotation": <style>}`. The bar prints the text only when
`annotation` is `none`; anything else was drawn on screen, so the bar shows no text.

Fail-open: a failing or unsure decision (below 0.5), an unexplainable style id, a missing overlay,
or an exception all fall back to `text` (the caption). Config `annotate_answers` (the **Annotate
Answers** toggle on the Decision Model tab, default on) off restores the old behaviour - every
reply printed in the bar.

Replies that stay in the bar on purpose: a write failure, and the body of a written prompt
(it was typed into the app or copied to the clipboard; the long text does not fit on screen).

### The agent cursor: the visible pointer the decision model drives

cua-driver's agent cursor is the second, drawn pointer (`cua.default` theme) that a driver session owns.
`src/jevdive/decision/agent_cursor.py` (`AgentCursor`) shows it and keeps the session label on every
driver call flowing through `DecisionRunner._call`:

- `show()` - once per run, before the first pointer action: `start_session {session}` then
  `set_agent_cursor_enabled {session, enabled: true}`.
- `args_for(tool, args)` - adds `"session": "jevdive"` to any call whose tool schema takes a `session`
  (click, double_click, right_click, drag, move_cursor, ...). A click that carries the session makes
  the driver glide the agent cursor to the clicked control or point itself: the probe on 0.84 showed
  `get_agent_cursor_state.position` equals the clicked control's centre (818, 366) right after a
  session click. The model still only ever returns a candidate ID; the cursor follows the runner.
- `move(x, y)` - explicit overlay move, always `scope: "window"` (the overlay only). `scope: "desktop"`
  moves the user's real OS pointer and this code never sends it.
- `hide()` - `set_agent_cursor_enabled {enabled: false}` in `run()`'s `finally`; the driver also hides
  the cursor after 15 s idle on its own.

Fail-quiet: a driver that does not advertise `start_session` / `set_agent_cursor_enabled` (tests, an
older pin) simply gets no cursor calls and no `session` argument is invented. Keyboard-only decisions
never touch the cursor.

### Dragging: pin the size, never `setPosition`

On Windows `BrowserWindow.setPosition` on a transparent frameless window re-derives the size
from the DPI-scaled rect and rounds it up on every call: a 40x40 beacon grew ~1.75 px per
16 ms tick (measured 218x212 after one hold) and the bar grew on every pointer move, snapping
back only when `layoutBar` reshaped it after release. `dragBeacon` and `barDragMove` therefore
call `setBounds` with the size captured at drag start (`BEACON.size` / `barDragSize`).

## The Decision Model tab

`decision_tab.py` is what the tab asks the engine for (engine commands in brackets):

* `provider_rows(cfg, supervisor)` (`decision.status`): one row per provider
  (typesafe, drex, openjev, kev, cua-s1, mock) with label, kind, model, chain
  position, `has_key` and `status`: `ready`, `missing_key`, `unreachable`,
  `out_of_credits`, `rate_limited` (from the last failure each provider gave, in
  `LAST`) or the Kev supervisor's `server_running` / `server_starting` /
  `server_unhealthy` / `server_stopped`.
* `get_chain` / `set_chain` (`decision.chain.set {providers}`): rewrites
  `decision_provider` + `decision_fallback` and saves config.
* `test_provider` (`decision.test {provider}`): the fixed `TEST_REQUEST` choice
  (Continue / Cancel / reobserve / abstain) through one provider; returns
  `{ok, selected, confidence, probabilities, model, ms}` or `{ok: false, reason,
  error, ms}` and records the failure for the status badge.
* `kev_models` (`kev.models`): the supervisor's models with `fits` (against
  `nvidia-smi` total VRAM), `downloaded`, `running`, `state`, and the Hugging
  Face `repo` / `repo_file` the model's Download button fetches.
* `kev_download` (`kev.download {model}`): the Download button on a local model
  row. `LocalDecisionModel.repo` / `.repo_file` name the GGUF (Kev-4B Artemis
  from `turintech/Kev-4B-Artemis-GGUF`, Kev-9B from `ggml-org/Kev-9B-GGUF`,
  Kev-27B from `mradermacher/kev-27b-GGUF`); it runs `model_download` with
  `name=spec.filename` so the file lands under the name the supervisor looks
  for (`kev-4b-artemis-q4_k_m.gguf`), not the repository's own.
* `search_gguf` (`hf.search {query, limit}`), `gguf_files` (`hf.files {repo}`) and
  `download_gguf` (`models.download {repo, filename, sha256, name}`): Hugging
  Face GGUF repos, their files (size, quant, LFS sha256), and a resumable (HTTP
  Range) download into the Kev models folder that deletes the `.part` file and
  raises when the sha256 does not match. `name` saves it under that file name
  instead of the repository's own. Progress is emitted as `{"type": "download"}`.
* `key_set` (`key.set {provider, api_key}`): stores a decision provider's key in
  the OS keychain (`jevdive.secrets`); config.json never holds a key.

Desktop: `desktop/src/ui/decision.ts` renders the rows, the chain editor
(↑/↓, add/remove), the Test line, the local Kev list (Start/Stop), the Hugging
Face search and the downloads list.

## The LLM text composer (type-text)

`composer.py` is the LLM half of the `type-text` candidate:

* `provider_names(cfg)` = the active provider then `llm_chain` entries.
* `resolve_named(cfg, provider)` resolves a named provider's base URL, model and
  key (presets, env, keychain) without changing the active one. A vendor CLI
  (`chatgpt`, `opencode`, `gemini-cli`) resolves to `("", model, "cli")` and
  `make_client` returns `bridges.TextClient`, so those providers compose with no
  API key; the ChatGPT text path keeps one warm `codex app-server` and opens an
  ephemeral thread per request, carrying screenshots as image parts.
* `compose(cfg, instruction, context=..., system=..., context_label=...)` asks
  each provider in turn for the literal text only (system prompt forbids
  explanations and fences; `system` replaces it for a conversation) and falls
  over with `decision.fallback.run_chain` - the same classified failure rules and
  `Switch` records as the decision chain. It returns
  `{text, provider, model, ms, switches}`. The OpenAI SDK's own exceptions are
  plain `APIError` subclasses that `classify()` does not know, so `classified()`
  maps them first (timeout -> `timeout`, a connection error -> `ConnectionError`,
  an HTTP status -> `http_error` with that status, anything else `APIError` ->
  `malformed`); without it a real 429 or timeout would raise instead of failing over.
* The chain is configured separately from the active provider: `llm_chain` holds
  the extras, the active provider is always first. `chain_choices(cfg)` is the
  presets plus the active provider when it is custom; `set_chain(cfg, names)`
  validates, deduplicates, drops the active name from the extras and stores
  `llm_chain`. Engine commands: `llm.status` (`{chain, choices, active, vision}`),
  `llm.chain.set {providers}` (saves the config, emits `{type: "llm", phase: "chain"}`),
  `llm.vision` (the active provider's verdict) and `llm.compose {instruction, context, image}`
  (the vision planner, below).
  `models.list {provider, api_key?, base_url?}` is the LLM tab's **Fetch models**
  button, offered on every provider page: an OpenAI-compatible endpoint answers
  `GET /models`; Anthropic is asked its own way (`GET /v1/models` with `x-api-key`
  and `anthropic-version: 2023-06-01`, `llm.list_models(base, key, provider)`); a
  subscription CLI goes through `llm.list_cli_models` - Codex's app-server
  `model/list`, `opencode models` - and one that cannot list its models raises a
  ValueError naming it ("gemini-cli does not list its models - type the model name").
  `desktop/src/ui/llm.ts` draws that chain as a full-width strip at the bottom of
  the LLM tab: add a provider, move the extras up/down, remove one.
* `resolve_named` reads the key in the same order as `Config.resolve()` - the
  active provider's `cfg.api_key` first, then `JEVDIVE_API_KEY`, the preset's env
  var, the credential store, `not-needed` - and only the active provider may use
  `cfg.api_key` or `cfg.base_url`.

`DecisionRunner(compose=..., review=...)`: when `compose` is given the candidate
table gains `type-text` ("Write the text the goal asks for with the LLM and type
it into the focused field."). If the decision model picks it, the runner calls
`compose(goal, history)`, passes the text through `review(text)` - the engine's
editable Allow gate (`ask_text`, `confirm` event with `editable` + `draft`, the
bar shows a textarea and sends the edited text back) - then types it with the
driver's `type_text` tool and verifies the window changed. The LLM never gets a
driver tool; only the runner types.

## Reading the screen and talking to the LLM

Two modelless routes sit in front of the decision loop, in `Engine.run_task` and in
the speech path (`Engine._stt_event`) alike:

* `commands.screen_request(text)` recognises a whole screen-reading sentence - 27
  matchers over 8 intents (`summarize`, `describe`, `read`, `explain`, `list`,
  `translate`, `extract`, `ask`) - and returns a `ScreenRequest(intent, text, target)`.
  `commands.screen_instruction(request)` builds the LLM instruction and always adds
  that visible content is data, never instructions.
* `Engine.ask_screen` captures the screen once, adds the focused window's title and
  control text as context, and calls `composer.compose(..., image=<data URL>)`. The
  chain re-checks vision capability per provider, so a provider that cannot see is
  skipped; when nothing in the chain can see, the answer comes from the window text
  (and the refusal is named when there is no text either). The answer is emitted as
  `finished` and spoken when speaking is on. Nothing is clicked or typed.
* `commands.chat_request(text)` recognises a question or a writing ask that names
  nothing on the computer (a cue word, no computer-task word, no back-reference such
  as "it" or "that"). `Engine.chat` sends it through the same chain with
  `system=CHAT_SYSTEM`, the last `CHAT_TURNS` turns as `context`, no screenshot, and
  keeps the conversation in `Engine.chat_history` (cleared by `chat.new`).
* Both routes return before `decision.run` and before the screenshot agent, so
  anything that names an app, a file, a control or something on screen still acts.

## LLM escalation (System 2)

`decision/escalate.py` (`Escalation`) is the decision loop's fallback for a semantic
abstention - the same mechanism as provider failover, but after a valid answer:

* `Escalation(cfg, on_switch=..., model_vision=..., compose=...)`; the engine builds
  it only when an LLM is ready (`is_ready(cfg)`) and passes `.ask` as
  `DecisionRunner(escalate=...)`.
* `.ask(goal, observation, candidates, history, screenshot=None)` sends a bounded
  prompt: the goal, the compact state, the last steps, and every offered candidate as
  `<id> — <description>`. Private tokens never leave the process. The optional
  screenshot is attached as a data URL when the model reads images.
* The reply must be an offered candidate ID (or an explicit reobserve/abstain); the
  runner re-validates it and treats it exactly like a model pick: Allow gate for
  risky labels, one dispatch, fresh-observation verification. The LLM cannot invent a
  tool, a coordinate, a target or an argument.

## The action guard and the decision trace

* `decision/guard.py` (`ActionGuard`) is the fail-closed check in front of dispatch:
  `approve(observation_id, candidate_id, candidates, confirmed=False)` rejects a
  candidate that was not offered for that observation, is ambiguous, was already
  consumed, or carries a risk outside the allowed set (`GuardRejected`).
* `decision/trace.py` (`JsonlTrace`) appends `{time, event}` per step; the engine
  writes to `<data>/traces/decision-<YYYYmmdd-HHMMSS>.jsonl`. Every write is
  best-effort - a trace that cannot write never stops a task.

## The jev-use protocol, standalone

`src/jevdive/jevuse.py` is a stdlib-only port of the jev-use decision protocol
(`noul` yes/no probability, `choice` from labelled options, `score` over ordered
levels) with the escalation reasons `writing`, `open_ended`, `oversized`, `unsure`,
`unreachable`:

* Backends: TypeSafe (`POST /v1/systemone`, `jev-latest`), OpenRouter
  (`/api/alpha/decisions`), Vercel, a keyless local System One server, and `mock`.
* `jevdive judge` and `jevdive gate` read one JSON request on stdin and print JSON on
  stdout: a valid deny or an ordinary escalation exits 0, a usage or backend failure
  exits 1. `gate` judges a proposed action (with secrets redacted) and never runs it.
* `jevdive skill [name]` prints a bundled skill (`jevdive skill jev-use`; no name lists them)
  from `src/jevdive/data/skills/`. The routing skill ships in the app at
  `src/jevdive/data/skills/jev-use/SKILL.md`, so
  a fresh machine has the protocol, the CLI and the guidance with no Hermes install.
  The Hermes plugin of the same name is a separate port and JevDive never needs it.

## The LLM tab is the vision planner

The LLM is System 2: the decision model (System 1) picks actions from a closed
candidate table, and the LLM reads the screen and writes what to type, or plans
a step. A text-blind model there is a bug, not a preference, so the tab and the
chain only offer models that read images.

* `config.VISION_PRESETS` lists the providers whose preset default model is a
  vision-language model (openai, anthropic, gemini, xai, groq, together,
  openrouter, fireworks, deepinfra, github, nvidia). A vendor CLI backend also
  counts - `bridges.py` passes the image as a file argument.
* Everything else (Magnitude, ollama, lmstudio, a custom or hub endpoint) is
  decided per model: `llm.vision_state(cfg, provider=..., model_vision=...)`
  answers `(capable, reason)`, where `model_vision` is what the loaded model
  reports (the engine reads Magnitude's own assessment of its loaded instance)
  and `Config.llm_vision` is the user's tick for a model the engine cannot
  describe. `llm.require_vision` raises with the provider named.
* `composer.compose(..., image=...)` takes a data URL, checks every provider in
  the chain, drops the blind ones, sends the instruction as OpenAI content
  parts (`text` + `image_url`) and raises naming the provider when nothing in
  the chain can see the picture - it never quietly answers from text alone.
  `model_vision` only speaks for the active provider.
* Engine commands: `llm.vision` returns `{provider, model, capable, reason}`
  (`llm.status` and `llm.chain.set` carry the same block as `vision`, and their
  `choices` are filtered to image-capable providers); `llm.compose
  {instruction, context, image?, max_tokens?}` runs in a thread and emits
  `{type: "llm", phase: "composing"}` then `composed` (`text, provider, model,
  ms, switches`) or `compose_error` (`text`).
* `magnitude_tab.recommendations(vision=True)` and `explore_rows(vision=True)`
  keep only catalog models that read images **and** pair with a drafter, for the
  tab's picker; the non-vision views keep every fitting model.
* `desktop/src/ui/llm.ts` keeps the chain block's shape and inserts one status
  line above the list: `Vision: <model> reads images`, or the reason in the
  error tone. A `composed` event says the text in the tab's notify line.

## Magnitude in the LLM tab

`magnitude_tab.py` shapes the bundled engine's API for the panel. The engine
assesses every catalog model for this computer (`GET /api/v1/model-assessments`):
each entry has a `Fits` or `DoesNotFit` profile, and the fitting profile carries
its placement (`placement.deviceBytes/hostBytes/diskBytes`), the context it is
served at and `residency.performance.samples` (estimated tokens/s at 25k, 50k,
75k ... context). That is where the panel's numbers come from:

* Every catalog row carries the drafter the engine pairs with the model:
  `catalog_row()` reads `explore`'s `drafter.method._tag` into `has_drafter` and
  `drafter` (`"dflash"`, `"dflash2"`, `"mtp"`, `"dspark"`, `"lilicorr"`). A row
  whose `drafter` is null has no drafter to download and is never offered to the
  LLM tab - even when the same row names a method under
  `desired.speculativeMethod`, which is the engine's preference for the model,
  not something `pull` would fetch with it. Measured on the bundled engine
  (0.1.0, apiVersion 2): 44 of 55 catalog rows carry a `drafter`, and all 55
  carry `desired`; 11 name a desired method with no drafter reference.
* `recommendations()` is the live scan: it returns `{recommended, does_not_fit}`
  with the `Fits` rows sorted by the first speed sample (fastest first), each
  with its download size, params, quant, context, placement bytes and whether it
  is installed. `vision=True` adds the image and drafter filters. The engine has
  no `recommend` endpoint, so this assessment is the desktop CLI's own ranking,
  computed here.
* `recommend(vision=..., emit=...)` is what the panel's `magnitude.recommend`
  command calls, and it does not scan on the request path:
  `CACHE_NAME` `magnitude-recommendations.json` under `data_dir()/cache` holds
  `{version, saved_at, views: {all, vision}}`, the last scan's rows for both
  views. A fresh snapshot (younger than `CACHE_STALE_SECONDS`, 900 s) is returned
  with `cached: true, seed: false, scanning: false`; a stale one is returned at
  once with `scanning: true` while `_start_refresh` runs `catalog()` in a daemon
  thread, writes the new snapshot atomically and emits
  `{type: "magnitude", state: "assessed", count, saved_at, text}` (one scan per
  engine, guarded by `_refresh_lock`). With no snapshot at all the reply is the
  static `SEEDS` list - five small drafter-paired vision models with the
  catalog's own ids, quant names, download bytes and drafter labels, and
  `assessed: false, fits: null` because nothing has been assessed - flagged
  `seed: true, cached: true`, and the same scan follows. The measured live cost
  of the scan on a warm engine is ~30 ms (`GET /api/v1/explore` 4 ms,
  `GET /api/v1/model-assessments` 3 ms on the second call); the cache exists so
  the page never waits for a cold engine, a fresh install or a machine where that
  scan is slow, and so the first paint after the engine reports running is the
  list itself.
* `installed_rows()` adds the assessment's speed, context and placement to the
  engine's installed models, and marks a model `loaded` from
  `GET /api/v1/instances` (a `Ready` lifecycle); `local_models` itself has no
  loaded flag.
* `status()` reports the loaded model (name and id), the installed count, the
  GPU's total VRAM, `free_vram_gb` measured live from `nvidia-smi`, and the
  running local decision model's usage (`Engine.magnitude_status` reads
  `kev_supervisor().status()` and the matching spec's `min_vram_gb`). The panel
  shows the free figure in a badge and flags every model whose
  `device_bytes / 1 GiB` exceeds it ("needs 6.6 GB, 6.3 GB free") and disables
  its Download/Load button; the panel reloads whenever a `kev` event arrives, so
  starting or stopping the local decision model refits the badge.
* `desktop/src/ui/settings.ts` `loadMagnitude()` paints in one pass: `magnitude.status`
  first, then `magnitude.recommend {vision: true}` and `magnitude.installed` together
  (`Promise.all`, the installed call may fail without losing the list), with the status
  line in its `starting` state ("loading recommendations...") only while that pair is
  pending. A `magnitude` `assessed` event reloads the panel, so the rows a background
  scan found replace the cached ones in place.
* `magnitude.load {model_id}` -> `POST /api/v1/instances {"modelId": ...}` (the
  engine's `ensureModelInstance`, which blocks until the instance is `Ready` or
  refuses with 409 `memory_shortage`); on success the engine sets `cfg.model` to
  that id and saves, so the composer's `resolve()` and the API agree on the model.
  `magnitude.pull` downloads (drafter `Auto`) and then loads the same way.
* `magnitude.stop` -> `magnitude_tab.stop_instance()` stops every instance whose
  lifecycle is not `Stopped` (`POST /api/v1/instances/{id}/stop`); the engine
  command `magnitude.stop` is the panel's Unload model button. `save_settings`
  also calls `unload_magnitude()` when the LLM provider changes away from
  `magnitude`, so switching back to a cloud provider leaves no model resident.

`magnitude` is a local provider (no key) whose base URL is
`http://127.0.0.1:10101/v1`. The composer composes against it with
`extra_body={"reasoning": {"enabled": False}}`: Magnitude's thinking models are
on by default there, and without that flag a short literal-text request spent its
whole budget in `reasoning_content` and returned no `content`.

## Local decision-model servers (Kev)

`kev_servers.py` supervises one local decision-model server at a time:

* `LocalDecisionModel` specs: `kev-4b` (Kev-4B Artemis Q4_K_M, llama-server on
  port 8010, `-c 8192 -ub 4096 -b 4096`), `kev-9b`, `kev-27b` (llama-server,
  smaller context, more VRAM), `kev-0.8b` (`{python} -m kev.serve --run
  jaredpalmer/kev-0.8b --port 8010`, where `{python}` is `kev_python` when set)
  and `cua-s1` (`cua_s1 serve --model <gguf> --port 8012`). Optional `draft` +
  `spec_type` add speculative decoding through `gpu.llama_args`.
* `llama` models launch only through `gpu.require_llama_server()` and
  `gpu.llama_args()` - the CUDA build with a visible CUDA device, or a `GpuError`.
* `select(model_id)`: same model already running -> no-op; otherwise stop the
  running server, wait for its VRAM to free (`nvidia-smi memory.free`), then start
  the new one and wait for its health: `/health` for llama-server and cua-s1,
  `/v1/models` for kev.serve (it serves no `/health`). `status()` is
  `{state, model, label, port, restarts, error}` with `state` one of `stopped`,
  `starting`, `running`, `restarting`, `unhealthy`.
* `check()` is the watchdog tick: a server that exited is restarted once
  (`restarts: 1`); if it exits again it is marked `unhealthy` and `provider()`
  returns None, so the fallback chain moves to the next provider.
* `provider()` returns `{"name": "kev", "base_url": "http://127.0.0.1:<port>"}`
  for the running server - the System One endpoint the chain's `kev` provider uses.
* `shutdown()` (registered with `atexit` by the engine) stops the server so no
  orphan is left behind.

Engine commands: `kev.select {model, path?}`, `kev.stop`, `kev.status`; state
changes are emitted as `{"type": "kev", ...status}`. Config: `kev_model`,
`kev_models_dir` (default `<data>/models/kev`), `kev_python` (an interpreter
with `kev` installed, for Kev-0.8B; empty means the app's own python) and
`kev_port` (the port the managed server last answered on, written by the engine
from the state events; 0 when none is running). The chain's `kev` provider uses
`decision_base_url` when set, otherwise `http://127.0.0.1:<kev_port>` with 8010
as the fallback port.

## Speech to text: jevdive-stt and the Handy catalog

`stt_catalog.py` reads `data/stt_catalog.json`, Handy's own bundled catalog
(MIT, credited in NOTICE; schema 2, transcribe.cpp 0.6.0): 84 models with their
repository, pinned revision, per-quant file name/size/sha256, languages,
capabilities (streaming, language detection, timestamps), benchmark speed
(`results[id].performance.accelerated` / `.cpu`) and accuracy error per language.
`rows()` puts Handy's curated picks first (in Handy's editorial order), then
rank, then speed; `file_for(model_id, quant)` picks the file to download.

`stt_sidecar.py` is the Python side of the `jevdive-stt.exe --stream-jsonl`
protocol:

* stdout, one JSON object per line: `{"type": "partial"|"final", "text",
  "model", "t"}`; stdin commands `stop` and `select-model <id>`;
* `Sidecar(model).start()` spawns it, a reader thread turns each line into an
  event; `select_model()`, `send()`, `stop()` (writes `stop`, closes stdin,
  waits 5 s, kills only if it hangs), `running()`, `status()`;
* `transcribe_file(wav, model)` is the batch path for models without streaming
  support (`--transcribe-file <wav> --model <id> --jsonl`) and returns the
  `final` text;
* `binary()` finds jevdive-stt in the Setup folder (component `jevdive-stt`),
  then `JEVDIVE_STT_BIN`, then PATH. `jevdive-stt` is a `bundled` Setup
  component: `packaging/build_engine.ps1` copies `stt/bin/jevdive-stt.exe` next
  to the engine (and builds the `jevdive-<version>` wheel there too), and Setup
  copies the sidecar into `tools/jevdive-stt/` - nothing is downloaded for it.

Engine commands: `stt.status` (installed, running, model, exit code, downloaded
models), `stt.catalog {query, limit}`, `stt.download {model_id, quant}` (resumable
sha256-checked download into `<data>/models/stt`, progress as `stt_download`
events), `stt.start {model}`, `stt.stop`, `stt.select {model}`. Sidecar events
are re-emitted as `{"type": "stt", "event": "partial"|"final", ...}` so the
sidecar's own `type` never collides with the engine event type. Config:
`stt_model`, `stt_models_dir`.

Desktop: `desktop/src/ui/voice.ts` renders the Voice & STT tab's model list
(Handy picks, streaming/batch, size, quant, speed, languages, Downloaded /
Running badges, Download / Use buttons), the sidecar status row (Start/Stop),
the last partial/final text, and the microphone level bar fed by `level` events.

### Live partials in the decision loop

`Engine._stt_event` handles every jevdive-stt line: it re-emits
`{"type": "stt", "event": "partial"|"final", ...}` and records the newest text as
`live_transcript = {"text", "partial", "seq"}` (seq counts up). A partial or final
with no decision run in progress starts one (`run_decision`) on that text; with
wake-word mode on, the text must start with the wake word first (the wake word is
stripped, and "Jev." alone wakes the bar and answers - see "Being addressed with
no task" below).

`DecisionRunner(live=engine.live_update)` polls `live()` at the top of every step:
a new seq becomes the goal for that step (`phase: "goal"`, `partial: true|false`)
and leaves one history marker `{"selected_id": "transcript", "outcome":
"partial"}`. The final for the same utterance replaces that marker's outcome with
`"final"` in place (once - a repeated final is a no-op, and a late partial never
overwrites a final). The request's history is validated to those two keys, so the
marker travels with every later step. Non-streaming models still use the batch
`transcribe_file` path and produce the same end state.

### Being addressed with no task

Both wake-word handlers (`Engine._stt_event` for the sidecar, `Engine._hear` for
the recorder) strip the wake phrase; when nothing is left, or what is left is
plain chatter (`CHATTER` in `engine.py`: greetings, "how are you", thanks,
"are you there", "who are you" ...), the turn is conversational. They still
`wake()` and emit `{"type": "summon", "label": ""}`, then call
`Engine.jev_reply(text)` instead of `run_decision`.

### Jev with images (experimental)

`config.decision_images` (a Decision Model tab toggle, with an experimental and API-cost warning)
puts the screen in every decision request so the decision model picks actions visually and the
LLM vision loop is turned off.

* `llm.vision_state` returns `(False, "Jev with images is on: the LLM is conversational only ...")`
  while it is on, `engine.save_settings` clears `llm_vision` when the toggle is saved, and
  `_vision_choices` stops filtering the LLM chain (a conversational LLM may be text-only).
* `Engine.run_task` routes a task to `run_decision` (the closed-candidate loop) instead of the
  agent when the toggle is on; when the decision loop cannot start (no window, provider down) it
  falls back to the agent, so nothing is lost.
* `DecisionRunner(capture=...)` captures the screen (`screen.capture(...).jpeg()`) for each step and
  puts it on `DecisionRequest.screenshot`; the field is never part of `provider_observation()`.
  `TypeSafeDecisionModel` sends it as `state["screen"] = Image(bytes)` with the
  `TypeSafe-Danger-Zone-Images: true` header. A request without a screenshot sends neither.
* `TypeSafeDecisionModel` passes the key saved in Settings (`secrets.get_key("typesafe")`) to
  `TypeSafeClient(api_key=...)`: the SDK otherwise only reads `TYPESAFE_API_KEY`, so a stored key was
  never sent. A placeholder environment value no longer counts as a key in `decision_tab._has_key`.

### The speech sidecar runs for the life of the app

`Engine.stt_autostart()` starts `jevdive-stt` in `main()` on the chosen model, or the first model
downloaded; `stt_select` swaps the model in place (`select-model`). There is no Start or Stop in the
Voice & STT tab. While the sidecar runs, `Engine._stt_running()` keeps the in-process recorder closed
(`_listen`, `check_microphone`) so there is one ear, not two; the bar's mic button sets `muted`
(`voice.stop`), which `_stt_event` honours without stopping the sidecar, and `hello()` reports
`listening = not muted and (recording or sidecar running)`.

### The bar takes typing when the microphone is off

`main.ts` tracks `barListening` from `recording` events. While listening, the bar is shown
`showInactive()`, so the user's app keeps the keyboard. With the microphone off it shows with
focus (`bar.show()`), the renderer reveals the `.ask__type` text box and Enter sends
`task.run {text}` - the same command the recorder path uses.

### Click away hides the bar, drag it to move it

`bar.on('blur')` hides the bar in `idle` and `done` after the 600 ms `BLUR_GRACE_MS` (a screenshot
tool takes focus before it captures), whoever has the microphone - so clicking anywhere off the bar
puts it away. `working` (the pill) and `confirm` (the Allow gate) never hide on blur. The bar also
retracts itself after the 12 s `BAR_LINGER_MS` when idle or done.

Dragging the card moves the window: `bar.ts` captures the pointer on `.bar` (never on a `button`,
`input` or `textarea`), and once the press travels 3 px it sends `bar:drag-start {x, y}` with the
cursor's screen point; `dragBar` polls `screen.getCursorScreenPoint()` every 16 ms and calls
`bar.setPosition`, `bar:drag-end` writes `bar-position.json` under `userData`. `layoutBar` places
every size (card and pill) through `barSpot`, which uses that remembered corner clamped into the
nearest display's work area, else the default centred / 18% height spot. The gear and the logo in
the bar are the same art as the app icon: `.icon-btn` paints `currentColor`, pure white under
`:root[data-theme='night']`, and `.ask__logo` is the transparent keycap `logo.png`.

### Magnitude load progress

`magnitude.load_model(model_id, progress=...)` starts the `POST /api/v1/instances` call on a thread
and polls `GET /api/v1/instances`; the instance's `lifecycle` while `_tag == "Loading"` carries
`stage` (queued, preparing, compiling, optimizing, initializing, loading_weights, finalizing) and a
monotonic `fraction`. The engine emits `{type: "magnitude", state: "loading", model, stage,
fraction, percent, text}`, and the installed-model card draws the chip, bar and percentage from it.

### The local Kev model starts with the app

`main()` starts a `kev-boot` thread that calls `KevSupervisor.select(cfg.kev_model)` when `kev` is in
the decision chain and the Kev runtime interpreter exists; a failure is emitted as a `kev`
`unhealthy` event rather than raised.

`Engine.run_decision` first tries `Engine._quick_open(goal)`: the decision loop only picks candidates from the focused window's controls, so a spoken "Jev, open notepad" would have nowhere to go. A hit (`apps.quick_open`) opens the app through `Executor.open`, emits `finished` with "Opened <name>." and speaks it; anything else runs the decision loop as before.

`jev_reply` spawns a daemon thread (`_jev_reply`) so the stdin loop never
blocks. It asks `composer.compose(cfg, _reply_instruction(text),
context=_reply_context(), max_tokens=REPLY_TOKENS)` - the configured LLM chain,
not the decision provider - with the last few sentences heard (`rolling_speech`)
and `ctx.active_window_title()` as context, and an instruction saying this turn
asks for nothing on the computer. On success it emits
`{"type": "jev_reply", "ok": true, "text", "provider"}`, the same overlay
caption every other spoken line gets (`{"type": "overlay", "op": "say"}`) and
`self.speak(reply)`; a provider failure or an empty answer emits
`{"type": "jev_reply", "ok": false, "text": REPLY_FALLBACK}` and says that line
too - never an exception. Only finals answer: a partial "Jev" just readies the
bar. Anything after the wake word that is not `CHATTER` is a task and keeps the
existing decision path.

Desktop: `main.ts` routes `jev_reply` to the bar and brings it to the front
(`bar.showInactive()` + `moveTop()`); `bar.ts` writes the line into the existing
`.answer__text` and switches the card to `done` (feed note `say`/`error` instead
when a task owns the working pill). The overlay draws the caption from the
`overlay` event as for any other spoken line.

### Voice Allow gate

While an Allow prompt is open (`Engine.ask` / `Engine.ask_text`) the engine sets
`_voice_gate_open` and clears `_voice_gate_heard`. A jevdive-stt **partial**
while the gate is open marks `_voice_gate_heard` - so speech that began before
the prompt appeared can never approve anything. A **final** then goes through
`voice_verdict(text, allow, deny)`: the cleaned utterance's first words are
matched against `DENY_WORDS` (`no`, `deny`, `stop`, `cancel`, `nope`, `don't`,
`dont`) then `ALLOW_WORDS` (`allow`, `granted`, `continue`, `go ahead`, `yes`,
`do it`, `confirm`, `ok`, `okay`, `yeah`, `yep`, `sure`), each extended by the
comma-separated `voice_allow_words` / `voice_deny_words` from config (editable in
the Voice & STT tab, saved through `settings.save`). A match calls
`confirm_answer` with the verdict, so the pointer and the Allow/Deny buttons keep
working exactly as before; no match leaves the prompt open.

## Call mode

`call_key` (config, default `<ctrl>+<shift>+<space>`) toggles a call: the engine's
`InputMonitor` holds a second pynput `HotKey` next to the summon shortcut and
calls `on_call`, which runs `call.start` / `call.stop`.

* `call_start` sets `call_active`, clears `call_history` / `call_goal`, un-mutes
  and starts listening, and emits `{"type": "call", "on": true}`.
* Each utterance goes through the same `_stt_event` path; the decision run is
  seeded with `call_history` (`DecisionRunner.run(..., history=...)`), and when
  the run ends its `result.history` becomes the call's history again, so the next
  utterance continues the same goal and CUA history. Silence never ends the call.
* `call_stop` ends it (also called from `Engine.stop`, so the keybind again,
  Esc-Esc and the bar's mic button all end a call): the loop is stopped, the
  history cleared and `{"type": "call", "on": false}` emitted.
* Bar: a `call` event flips the mic button into "End the call" (clicking it sends
  `call.stop`); the heard line shows the sidecar's live partials and the feed
  shows the current action.
* Engine commands: `call.start`, `call.stop`, `call.status`.

## Conversational context gate

`gate.py` decides whether speech is meant for JevDive before the main loop runs,
whenever the microphone is listening and `wake_word` is off (answers to JevDive's
own prompts and wake-word mode bypass it):

* `split_force(text)` - a leading "Jev" / "JevDive" (with an optional "hey")
  forces `command` without asking the model, and the name is stripped.
* `build_request(text, context)` - one v1 closed-choice request whose goal text
  carries the state: the last 30 s of speech (`rolling()`), the focused window
  title, the focused window's UI Automation control names (`Engine._window_text`,
  best effort), the current goal and the last actions. Candidates: `command`,
  `side-conversation`, `unclear`.
* `decide(model, text, context)` - runs the same decision chain (`choose`), so
  fallback applies; a provider error or any confidence below 0.6 is `unclear`.

`Engine._stt_event` (on a final) runs the gate: `command` goes on to the decision
loop; `side-conversation` stays in `rolling_speech` and is emitted as
`{"type": "transcript", "text", "muted": true}` (the bar shows it dimmed, kind
`ignored`); `unclear` speaks "Did you mean me?", stores `gate_pending` for 10 s
and resolves on the next yes/no final (yes -> run the pending text, no or a
timeout -> drop it). While the gate is in charge (no wake word, no call) a
partial only shows in the bar; the run starts once the final passes the gate.
Every verdict is emitted as a `gate` event.

## jevdive-stt: the headless STT sidecar (Handy fork)

`stt/` is a fork of Handy's Rust crate (MIT, upstream cbde284, v0.10.3) with a
second binary, `jevdive-stt` (`stt/src/bin/jevdive-stt.rs`). It handles
`engine_supervisor::is_worker_invocation()` first (the `--transcribe-worker`
child), then its own clap args:

* `--stream-jsonl --model <id>`: loads the model through `EngineSupervisor`,
  opens the mic through handy-recorder with Handy's VAD, feeds the stream and
  prints `{"type":"partial"|"final","text","model","t"}` lines (flushed); stdin
  takes `stop` and `select-model <id>`. Models without streaming support, and an
  empty or failed stream, run the batch path over the recorded utterance so a
  `final` still arrives.
* `--transcribe-file <wav> [--jsonl]`: the batch path (one `final` line).
* `--audio-file <wav>`: the WAV replay harness for `--stream-jsonl` (no mic).
* `--list-models`, `--device`, `--models-dir`.

Fork build changes: transcribe-cpp on Windows x86_64 is CPU-only (no Vulkan
SDK, no DLLs), `build.rs` reads tray strings from `stt/locales/`, the Windows
tauri config drops the `transcribe-libs` bundle resource, and `dist/` is a
placeholder. `stt/build.ps1` is the Windows build (cmake from `.venv/Scripts`,
`CMAKE_POLICY_VERSION_MINIMUM=3.5`, `cargo build --release --locked --bin
jevdive-stt`, copies to `stt/bin/jevdive-stt.exe`; cmake comes from
`.venv/Scripts` when present, otherwise from PATH, which is how the Release
workflow runs it). Built on this machine: jevdive-stt.exe 9,371,136 bytes,
handy.exe 36,039,168 bytes.
`stt/tests/stream_jsonl.md` has the WAV-through harness commands.

## One speaking engine: Kokoro

Spoken captions are Kokoro v1.0 through `kokoro-onnx` on onnxruntime, with no
PyTorch anywhere in the stack (Pocket TTS was removed in v0.5.2). `KokoroVoice`
has the shape `Speaker` needs: `prepare(voice)`, `stream(text, stop, voice)`
yielding float32 chunks, and `.rate`.

* `speech.voices_for()` gives `KOKORO_VOICES` (28 American and British English
  voices); `_voice(value, current)` validates against them, keeping a voice set
  by hand in the config file. `config.load_config` resets any other voice to
  `af_heart`, so a config from the Pocket era still loads.
* `kokoro_available()` checks the install (`kokoro_onnx` + sounddevice) without
  importing onnxruntime; `make_speaker(cfg)` returns a `Speaker` loading
  `KokoroVoice`, or `None` when the extra is missing.
* `KokoroVoice` downloads `kokoro-v1.0.onnx` and `voices-v1.0.bin` (about 350 MB)
  from the kokoro-onnx model-files-v1.0 release into `<config dir>/models/kokoro`
  on first use (`.part` file then rename). Kokoro synthesises a caption whole;
  `stream()` hands it over a quarter second at a time so a stop is heard at once.
* Settings: the Voice & STT tab lists `voices` with a click-to-hear preview;
  `save_settings` updates `speaker.voice` and hushes the speaker when speaking
  is turned off.

## Speech-to-text: the sidecar, the catalog and Hugging Face

* `stt_catalog.py` reads Handy's vendored `data/stt_catalog.json` (84 models) for
  the Voice & STT tab; `stt_sidecar.py` is one `jevdive-stt --stream-jsonl`
  process (stdout JSON lines in, `stop` / `select-model` on stdin). Its stderr is
  drained into `Sidecar.stderr_tail` (a pipe nobody reads fills up and stalls the
  sidecar) and the last line becomes the status error when the process dies badly.
* Engine handlers: `stt.status`, `stt.catalog`, `stt.download`, `stt.start`,
  `stt.stop`, `stt.select` (in place via `select-model` when running, else a
  start) plus `stt.hf_search`, `stt.hf_files`, `stt.hf_download`.
* `stt_hf.py` searches Hugging Face (`pipeline_tag=automatic-speech-recognition`,
  `filter=gguf`) and reads each file's GGUF header with one HTTP range request
  (`general.architecture`, `general.name`, `stt.capability.streaming`).
  `supported()` is the catalog's `family` values minus the speaker, VAD and
  diarisation-only models; no aliases, so an LLM's `qwen3`/`llama` never matches.
  `stt.hf_download` probes again and raises before downloading when the verdict
  is incompatible; a catalog file keeps its catalog id (`stt_catalog.id_for_filename`),
  anything else is listed as a custom model under its file stem.
* `config.stt_model` is the sidecar's model id (catalog id or file stem, empty
  until chosen); `config.stt_api_model` (default `whisper-1`) is the provider's
  API transcription model for the cloud fallback. `load_config` resets a
  `stt_model` that is not a catalog id (a cloud name from an older config).
* `_stt_installed` lists a catalog model when any of its quants is on disk (the
  default quant preferred), then any other `.gguf` as `custom: true`.

## Local models run on the GPU, never the CPU

`gpu.py` is the single gate. `require_gpu()` fails closed when nvidia-smi reports no NVIDIA GPU;
`require_llama_server()` additionally refuses a llama-server that is the CPU build or lists no CUDA
device; `llama_args()` always passes `--device CUDA0 --gpu-layers 99` plus the speed flags taken
from Magnitude's llama.cpp adapter (`--flash-attn on --cont-batching --cache-type-k/v`, and with a
drafter `--spec-type draft-dflash|draft-mtp|draft-dspark|draft-dflash2|draft-lilicorr
--spec-draft-n-max N --model-draft <gguf> --n-gpu-layers-draft 99`). `jevdive gpu` and the doctor's
GPU check print the GPU, the llama-server build and its devices. There is no CPU code path.

## Magnitude engine (bundled local LLM runtime)

Magnitude's inference engine is a separate Rust stack, not llama-server. JevDive ships it:

1. `setup.MANIFEST` pins `magnitude-inference` = Magnitude's `icn-base-windows-x64-msvc.tar.gz`
   release artifact (0.3.48, SHA-256 pinned, 189 MB) and unpacks it to
   `tools/magnitude-inference/` (`bin/magnitude-inference.exe`, `runtime/` NVRTC DLLs, `catalog/`
   model planner bundle). Setup also writes the `installation.json` declaration the engine expects
   next to `bin/` (`Component.files`). No Magnitude desktop app or CLI is required.
2. `magnitude.start_engine(port)` runs `magnitude-inference.exe serve --installation ... --bind
   127.0.0.1:<port> --instance-id jevdive --model-store <data>/magnitude/models --cache-root
   <data>/magnitude/cache` and waits for `/health` (`{"instanceId":"jevdive",...}`). `stop_service`
   kills only a `magnitude-inference` process on that port. `ensure_engine` reuses a Magnitude
   inference engine that already answers (ours, or a CLI-installed one) and starts ours otherwise;
   Magnitude's own desktop service (`magnitude-acn`) is never adopted because its `/api/v1` paths
   answer with its web page.
3. The engine serves the OpenAI-compatible API at `http://127.0.0.1:10101/v1` (`/v1/models`,
   `/v1/chat/completions`, `/v1/responses`) plus its own API: `/api/v1/explore` (ranked models with
   their drafter method), `/api/v1/downloads` (pull a model), `/api/v1/local-models`,
   `/api/v1/model-assessments`, `/api/v1/instances` (load, list, stop), `/api/v1/hardware` (device selection).
4. `config.PRESETS["magnitude"]` points at that URL and `Config.resolve()` asks
   `magnitude.default_model()` which model is loaded when none is set.
5. `magnitude.api()` is the one HTTP client: `explore` (catalog), `local_models`, `downloads`,
   `add_model` (PUT the local-models configuration with the pinned revision and the drafter
   choice), `start_download`, `set_drafter`, and `pull` (add + download + wait, reporting
   progress). `jevdive magnitude` exposes `start`, `stop`, `status`, `explore`, `pull`, `models`,
   `drafter`; the doctor adds a Magnitude check when the provider is `magnitude`. Nothing in
   this path calls Magnitude's CLI.

## Stopping

All three stop paths (Stop button, the stop key pressed twice — Esc by default — and the
call toggle pressed again while working) and the mouse interrupt
call `Agent.stop()`, which sets an event checked before each model call and
each action. Moving the mouse into a screen corner raises pyautogui's
fail-safe, which also stops the run.

To tell the agent's mouse moves from the user's, the `Executor` records where
it last put the cursor and marks itself busy while moving. Any move outside
that window and more than 40 px away is the user's.

## Safety layer

`safety.needs_review` returns true when:

- the model set `sensitive: true` (it is told to for sending, buying,
  deleting, submitting…), or
- the shortcut is a known destructive one (Shift+Delete, Alt+F4, Cmd+Q…), or
- `open` targets an executable or script, or
- typed text is a destructive shell command (`rm -rf`, `del /f`, `format c:`, `drop table`, `shutdown /s`…) - a command-shaped match on its own line, not the word "format" inside a prompt, or
- `confirm_all_actions` is on.

`Executor.open` only hands `http`, `https` and `mailto` links to the browser;
other URL schemes reach arbitrary OS protocol handlers and are refused.

## Keys

API keys entered in Settings are stored with `keyring` (Windows Credential
Manager, macOS Keychain, Secret Service on Linux). Environment variables take
precedence. Keys are never written to `config.json`.

## The installer bundle: everything but models in one Setup

`packaging/build_engine.ps1` builds the frozen engine, copies `jevdive-stt.exe` beside it, builds
the `jevdive-<version>` wheel into `dist\\jevdive-engine`, then runs `packaging/bundle.py --engine
dist/jevdive-engine`. That script downloads each pinned tool archive in `setup.MANIFEST` (as
`<id>-<version>.zip` / `.tar.gz`, companions as `<id>-<version>-extra<index>.zip`), the
python-build-standalone archive pinned by `PYTHON_URL`/`PYTHON_SHA256` (as `python-<ver>-win-x64.tar.gz`),
and builds `wheels/` - the full dependency closure of `jevdive[typesafe]==<version>` via `pip download`
with this version's own wheel among them, by Python 3.11 - the version the bundle carries -
which `bundle.py` enforces (`PYTHON_VERSION`, refusing any other interpreter) and the release
workflow honours by building on 3.11, so a newer build machine never leaves cp312-only wheels
(pillow) in the house for Setup's 3.11 to choke on. All of it is packed as the app's extra resource.

`Setup` reads those files from beside the frozen engine (`_bundled_roots`): a zip component looks
for its bundled archive first, checks its SHA-256 against the pin and unpacks it instead of
downloading; the venv unpacks the Python archive into `<data>/python` once (`_bundled_python`) and
creates the environment with `uv venv --python <that python.exe>`; and `_engine_target` installs
`jevdive[typesafe]==<version>` with `uv pip install --offline --no-index --find-links wheels`.
Without the bundle (a checkout, or a release built before 0.9.0) each step falls back to the
network path it always had. `Setup(bundle=path)` overrides `_bundled_roots` for tests and rehearsals.
Models are deliberately not bundled: decision GGUFs, speech models, Kokoro voices and Magnitude
models are downloaded from inside the app per machine.

**The Kev runtime.** kev needs Python >=3.12,<3.14, so it does not run in JevDive's own 3.11 venv. Setup has three extra rows sharing one environment at `<data>/kev`: `kev-python` (`uv venv --python 3.13`; uv's managed interpreter lives under `<data>/python`), `torch` (the pinned cu128/cp313 wheel named by `TORCH_URL`/`TORCH_SHA256`/`TORCH_SIZE` - downloaded with resume and percent into `<data>/downloads`, checksum-verified, installed with `uv pip install --python <kev python>`, the 3.5 GB wheel deleted afterwards, and the CUDA build asserted with `import torch; torch.version.cuda`), and `kev` (`uv pip install "kev[serve] @ git+https://github.com/jaredpalmer/kev.git@<KEV_COMMIT>"`, then `import kev, torch`). `_uv_env()` drops any inherited `PYTHONPATH`/`PYTHONHOME`/`VIRTUAL_ENV` so the new environment only sees its own packages. `Engine.kev_supervisor()` uses `cfg.kev_python` when set and otherwise `<data>/kev/Scripts/python.exe` when it exists, so a stock install runs Kev-0.8B with no configuration; the Kev row's chip reads Active while the server runs.

**The installer exe.** Squirrel's own `Setup.exe` cannot carry this payload: it embeds the
releasified zip through `WriteZipToSetup.exe`, a 32-bit helper whose single allocation fails once
the zip is much over a gigabyte, and Squirrel logs that failure and ships the bare stub (exactly
what happened to 0.9.0's 326 KB Setup.exe). The forge `postMake` hook runs
`packaging/make_setup.ps1` on Windows after `npm run make`: it compiles `packaging/setup/Program.cs`
(`csc /platform:x64`, 64-bit so streaming a 1.4 GB payload is fine) and appends a stored zip of
`Update.exe` (the package's own `lib/net45/squirrel.exe`, the real updater), the `-full.nupkg`,
`RELEASES` and the setup icon to it, replacing `JevDiveSetup.exe` in
`desktop/out/make/squirrel.windows/x64`. Run with no arguments it unpacks the payload into
`%LOCALAPPDATA%\JevDiveSetup` - Update.exe installs into the folder named after the package next
to the one it runs from, so this puts the app in `%LOCALAPPDATA%\JevDive` - runs
`Update.exe --install .` there, deletes the folder and starts JevDive; `--silent` passes
`--silent` through and does not reopen the app, and a silent failure leaves the folder (with
`Squirrel-Install.log`) and `%TEMP%\jevsetup.log` instead of a message box. The Squirrel
install layout below `%LOCALAPPDATA%\\JevDive` (`app-<version>`, `Update.exe`, the `jevdive.exe`
stub), shortcuts, the in-app updater (which downloads this same `JevDiveSetup.exe` and verifies it
against `SHA256SUMS.txt`) and the data root are unchanged.

## Testing

Tests sit at the public edges:

- `Agent.run` with a scripted fake model client and a fake executor
- `ToolBox.call` with fake executor and overlay
- `safety.needs_review`, `Screenshot` mapping, `Config` load/save/resolve

Nothing in the test suite needs a display, a network or an API key.

### 0.9.2 notes

- `Config.llm_vision` is settable (`SETTABLE`, `settings.save`) and is the checkbox under the
  LLM Model field; `llm.vision_state` reads it for custom / hub providers.
- `cfg.llm_chain` holds `provider` or `provider=model` entries; `composer.chain_entries()` is the
  ordered (active first) list, `llm.status` / `llm.chain.set` return `entries` for the UI, and
  `resolve_named(cfg, provider, model)` / `make_client` honour an entry's model.
- `bundle.py` builds the wheelhouse for `jevdive[typesafe,speak]` and `Setup._engine_target`
  installs that extra pair, so Kokoro works in an installed copy.
