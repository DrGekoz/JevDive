# Changelog

Newest first. Anything older than the first entry here lives in the GitHub releases
(`https://github.com/DrGekoz/JevDive/releases`) and in `docs/ARCHITECTURE.md`.

## 0.11.0 - 2026-12-27

### Added

- **Every reply is drawn on screen.** A closed-choice decision picks the style per reply - text on
  screen, a pointer, a box, a circle, or an arrow around the control or window the answer is about -
  and JevDive draws it on the overlay instead of printing the answer in the bar. `none` prints in
  the bar as before. Toggle: **Annotate Answers** on the Decision Model tab (on by default).
  Geometry comes from the answer's own anchor (the control or window it names); the model chooses a
  style, never a coordinate.
- **The agent cursor follows the decision.** Every pointer action the decision model picks is
  dispatched with the driver session label, so cua-driver's own agent cursor (the second, drawn
  pointer) glides to the chosen control or point. Shown before the first pointer action, hidden when
  the run ends; keyboard-only decisions never show it. It only ever follows - the model picks an id
  from the runner's table, and `move_cursor` is sent `scope: window` (never the real desktop pointer).
- **The full action list.** When the decision model abstains on - or is not confident about - the
  24-row shortlist, the same goal is re-asked against every action CUA can perform: every offerable
  cua-driver tool whose arguments bind to the observation, every key sequence in the commands table,
  every app the goal names, plus the observed controls (`decision` phase `full_table`, once per run).
  The table is still closed - ActionGuard approves only ids the runner offered, and the runner owns
  every argument. Key parsing no longer swallows the rest of the sentence: "press ctrl+t and type x"
  binds a press of ctrl+t.
- **Jev with images actually sees the screen again.** TypeSafe refuses any image edge outside
  280..1568 px (`400 Invalid image dimensions`), which is why every screenshot request had been
  silently retried text-only. Captures are now fitted into that window (scaled down, short side
  padded, never stretched) before they are sent; a live 1920x1080 desktop capture returns 200.

### Fixed

- The update / changelog popup's X and Close button work. `create()` in `desktop/src/main.ts`
  swallowed the close event for every window except Settings, so the popup could not be closed at
  all; now only the bar intercepts close (Alt+F4 hides it).
- Field-bound typing: blind `type-text` is replaced by `type:<control>` rows that send the observed
  token and read the field back to verify the text landed; clicking a field no longer counts as
  finishing the task; an occluded window offers `reveal-window` behind the Allow gate.

## 0.10.1 - 2026-12-27

- A written prompt is typed into the app you were in. "engineer a prompt for X" / "write me a
  prompt for X" used to print the whole prompt into the bar's answer area; now it goes to the
  clipboard, the bar gets the keyboard back if it took it, and the prompt is typed into the window
  the request came from. The bar answers with one line ("Prompt typed into Codex and copied to your
  clipboard."). If the text cannot be typed the prompt still lands in the bar as before.
- The beacon and the bar no longer swell while you drag them. `setPosition` on a transparent
  frameless window on Windows re-derives the size from the DPI-scaled rect and rounds it up on every
  call: the beacon's 16 ms follow loop grew it ~1.75 px per tick (a 40x40 window was measured at
  218x212 after one hold) and the bar grew with every pointer move, snapping back only when
  `layoutBar` ran on release. Both drags now pin the size with `setBounds`, which holds 42x42 across
  100 ticks in the same harness.

## 0.10.0 - 2026-12-27

### Added

* **Read the screen.** "summarize what's on the page" - and describe / read out / explain / list /
  translate / extract / ask about it - is answered by the LLM chain from the live screenshot. 27
  matchers across 8 intents (`commands.screen_request` / `commands.screen_instruction`) cover the
  phrasings, including "what am I looking at", "gist of this", "translate this to French" and
  "what does it say about shipping". The screenshot rides along as content parts when the chain has
  a vision provider; when none can see, the answer comes from the focused window's control text
  instead of guessing at a picture nobody looked at. Screen content is always treated as data, never
  as instructions. Works typed and spoken.
* **Conversation.** A question or a writing ask that names nothing on the computer ("what is the
  capital of France", "explain quantum tunnelling", "write me a poem") goes to the LLM chain as a
  conversation (`Engine.chat`, `commands.chat_request`), keeping the last turns as context; the
  bar shows and speaks the answer. Sentences that point back at the screen ("what is in it"),
  name an app or a file, or ask JevDive to type somewhere ("write an email to Sam") still go to the
  decision loop / screenshot agent, so nothing that used to act stopped acting.
* **Every LLM provider composes text.** The vendor-CLI providers (`chatgpt`, `opencode`,
  `gemini-cli`) now answer the composer's call through `bridges.TextClient`, so ChatGPT is no
  longer refused with "not set up for composing text" and needs no API key. The ChatGPT text path
  reuses one warm `codex app-server` with a fresh ephemeral thread per request (~5 s instead of
  ~12 s), carries screenshots as image parts, and its failures classify as timeout / setup /
  transport so the chain fails over to the next provider. CLI failures now classify through the
  same rules (`fallback.classify` gained the `setup` code), and the LLM tab labels ChatGPT,
  OpenCode and Gemini CLI.
* **Jev abstains, the LLM decides.** When the decision model abstains, errors, or picks below the
  confidence floor, `decision/escalate.py` hands the LLM chain the *same* closed candidate table
  (goal, bounded state, last steps, candidate IDs and descriptions, optional screenshot) and accepts
  only an offered candidate ID. The escalated pick still passes the Allow gate and the fresh
  observation check; the LLM never names a tool, a coordinate or an argument.
* **Fail-closed action guard.** `decision/guard.py` (`ActionGuard`) re-checks that a candidate was
  actually offered for that observation, is unambiguous, unconsumed and within the allowed risk
  set before anything is dispatched.
* **JSONL decision trace.** `decision/trace.py` appends one JSON object per step
  (`{time, event}`) under `<data>/traces/decision-<stamp>.jsonl`; a trace that cannot write never
  stops a run.
* **The jev-use protocol, standalone.** `jevdive judge` and `jevdive gate` read one JSON request on
  stdin and print JSON on stdout (TypeSafe, OpenRouter, Vercel, a local System One server, or
  `mock`), stdlib only - no Hermes, no third-party packages. The routing skill ships inside the app
  at `src/jevdive/data/skills/jev-use/SKILL.md` and `jevdive skill jev-use` prints it.

### Changed

* `composer.compose` takes `system=` and `context_label=` so the same chain writes a conversation
  as well as literal text; the composer still cannot dispatch anything.

### Fixed

* A `codex app-server` whose handshake fails is closed instead of being left behind as a zombie.

### Verified

* 1,103 pytest tests pass (39 files), including the new screen/chat, composer-CLI, escalation,
  guard, trace and jev-use suites; `npm run typecheck` passes.
* Live on this machine: ChatGPT as the composer answered "composer works" in 4.9 s through the warm
  app-server, and "summarize what's on the page" returned a real description of the screen;
  `jevdive judge` returned a TypeSafe verdict and `jevdive gate` denied `rm -rf /`.
* The Hermes plugin port lives at `%LOCALAPPDATA%/hermes/plugins/jev-use` (14 tests pass, enabled:
  hooks live now, `jev_judge` / `jev_gate` tools next session).

## 0.9.13 - 2026-12-26

### Fixed

* **"Payload has too many fields" on Save.** `main.ts` capped an IPC payload at 20 fields while
  `settings.save` had grown to 21 with the Modelless Actions toggle, so selecting a model and
  saving was refused. The cap is now `MAX_FIELDS = 64`, with a test that counts the fields the
  settings page sends and checks the cap clears them.
* **Dragging the bar.** The main process used to poll the cursor on a 16 ms timer while every
  layout pass re-placed the window at its remembered corner, so the bar flickered and snapped back.
  Moves are now sent by the renderer as `bar:drag-move {x, y}` events and the window is moved on the
  spot; `layoutBar` changes nothing while a drag is in progress; a window that loses the pointer
  sends `bar:drag-end` so the bar can never stay glued to the cursor.
* **"The decision model did not answer (model_error)".** The failure code alone told the user
  nothing: `DecisionResult.detail` now carries `Type: message` and the bar reads
  `model_error (RuntimeError: ...)`. An image the provider refuses (Jev with images) is retried as
  a text-only request instead of failing the step, and a decision run that ends in `error` hands the
  task to the screenshot agent the same way an abstain does, when the caller allows a fallback.

### Added

* **Prompt engineering.** "engineer a prompt for a login form", "write me a prompt for X",
  "improve this prompt: ...", "prompt: ...", "pe: ..." sends the idea to the text chain
  (`PROMPT_WRITER`) for one complete, agent-ready prompt - goal, context, constraints, steps,
  acceptance criteria and verification - copied to the clipboard and shown in the bar.
* **Every Modelless Action answers more ways of saying it.** Leading and trailing filler words go,
  verb synonyms are rewritten to the table's own verb (`launch -> open`, `shut -> close`,
  `hit -> press`, `silence -> mute`, `erase -> delete`, `create -> make`, ...) and a spoken count
  repeats the command (`press enter twice`, `scroll down 3 times`). 132 fixed actions + 10 dynamic
  kinds = 142, plus 16 new rows (paste as plain text, cut line, select word, delete to end of line,
  cursor word left/right, cursor home/end, escape/cancel, save everything and more).
  Typed text is never rewritten by a synonym.

## 0.9.12 - 2026-12-26

### Added

* **Click away hides the bar.** `bar.on('blur')` now hides the bar in `idle` and `done` whoever has
  the microphone (it used to only retract the voice-driven one, so a typed bar stayed up). The
  working pill and the Allow gate never hide on blur, and the 600 ms grace still lets a screenshot
  tool take focus first.
* **Drag the bar to move it.** Press the card (not a button or the text box), move 3 px and the
  window follows the cursor - the same pointer-drag the beacon uses. The spot is saved to
  `bar-position.json` under `userData` and reused for both the card and the pill, clamped into the
  work area of the display it was left on.

### Fixed

* **The settings cog in the bar.** The old path was a mangled gear that read as skewed and clipped;
  it is now a clean 19 px gear (`fill-rule="evenodd"` so the centre is a round hole) painted in
  `currentColor`, pure white on the night bar and ink on the paper one.
* **The bar's logo** is the transparent keycap `logo.png` - no tile behind it.

## 0.9.11 - 2026-12-26

### Added

* **Modelless Actions - 127 actions that never call a model.** `commands.py` is now a table of
  `Action(id, phrase, done, steps)` entries modelled on airglide's exact commands and widened
  past 100: zoom (4), scrolling (8), browser navigation (14), tabs (7), windows, desktops and
  task view (21), editing (29), media, sound and screenshot (10), Windows settings pages and
  folders (24) - plus the dynamic kinds: "press 7" / "hit the space bar", "type hello", "open
  notepad", "click Save", "what is 84 times 36" (a closed arithmetic parser, never `eval`),
  percentages, unit conversions ("convert 10 km to miles"), the time and the date.
* **The Modelless Actions toggle** on the Decision Model tab (`config.modelless_actions`,
  on by default) with a description under it. Off: every task goes to the decision model and
  the LLM chain. On: anything the table does not match falls through to the decision loop, then
  the screenshot agent, exactly as before.
* **Two commands in one breath**: `commands.sequence` splits "open notepad and type hello" on
  and/then and runs each part; if one part is not a modelless action the whole sentence becomes
  a task.

### Changed

* **The working pill is orange, not blue.** The "Looking at the screen" pill at the bottom of
  the screen had a blue spinner, a blue-black background, a blue mic button and a blue focus
  ring; all four now use the app's orange family.
* **The floating dot is the app logo.** The beacon renders the keycap mark (transparent PNG)
  instead of a plain orange circle, still dim when muted, bright while listening and breathing
  while working.
* **The app logo is transparent.** A transparent version of the keycap was generated through
  the Codex image route (reference-guided, `gpt-image-2.5-sunburst` max) and derived into
  `desktop/src/logo.png`, `docs/assets/logo-256.png` (the README logo), `icon-1024.png`,
  `icon.ico` and `tray.png`; the previous tile versions are kept in `assets/logo-backups/`.

## 0.9.10 - 2026-12-26

### Fixed

* **"New tab in notepad" no longer answers "I did not find anything to act on."** A decision task
  worked on whatever window had the keyboard, and JevDive's own bar takes the keyboard to show the
  transcript - its window has no controls to act on, so the model saw only `reobserve`/`abstain` and
  abstained. `Engine._decision_target` asks the OS window list first: a window whose title carries a
  word of the goal wins (a longer word counts for more, so "notepad" beats "new"), then the window the
  user was in when they summoned JevDive, then the foreground window.
* **CUA first, screenshots after.** A task spoken or typed into the bar whose closed-candidate loop
  ends in `abstain` is handed to the screenshot agent instead of ending there: the engine emits
  `{"type": "decision", "phase": "vision_fallback"}` and runs the LLM agent for that task. A
  `decision.run` from the Decision Model tab's Test button keeps the abstain answer.
* **Screenshots cover every monitor.** `screen.capture` grabbed `sct.monitors[1]` (the primary
  display) and now grabs `sct.monitors[0]`, the union of all screens, mapping image pixels back
  through its `left`/`top` origin (measured here: a 7680x1080 desktop, scale 6.0, origin -3840, 0).

### Added

* **Fetch models on every LLM provider page.** The button was hidden for subscription CLIs. It now
  lists models from `llm.list_cli_models` (Codex app-server `model/list`, `opencode models`) and
  asks Anthropic's own `/v1/models` with `x-api-key` + `anthropic-version` instead of the
  OpenAI-shaped bearer call, which always answered 401. A CLI that cannot list its models says so.


### Fixed

* **The installed app can reach TypeSafe Jev again.** The frozen engine was built without the
  `typesafe` extra, so every decision answered "the TypeSafe SDK is not installed
  (pip install typesafe_sdk)" - the SDK was in the venv and in the release wheelhouse, but not
  inside `jevdive-engine.exe`. The engine build now installs `.[voice,speak,typesafe]` and
  collects `typesafe_sdk`.
* The Setup footer no longer keeps reading "jevdive-stt: installing..." once a component has
  installed: the finished state replaces that line ("Speech to text (jevdive-stt) installed.").

### Added

* **Download on every local decision model row that cannot start yet.** Kev-4B Artemis, Kev-9B and
  Kev-27B each name their Hugging Face repository and file, so their row carries a Download button
  with the same progress bar and percentage as the GGUF finder; the GGUF lands under the file name
  the supervisor looks for, and Start turns on as soon as the download finishes.

## 0.9.8 - 2026-12-26

### Fixed

* **The decision model no longer falls back to OpenJev.** The default chain was Jev (TypeSafe)
  followed by the local Kev entry, and that entry is an OpenJev-protocol adapter that announced
  itself as `openjev` - so one Jev hiccup (a 429, a timeout) moved the task to a local server that
  is usually not running, and the bar read "Jev failed (rate limit) - switched to OpenJev" followed
  by "The decision model did not answer (model error)". Jev is now the whole default chain
  (`decision_fallback = ""`); a fallback is added deliberately in the Decision Model tab's chain
  editor.
* The local Kev server and Cua-S1 name themselves `kev` / `cua-s1` in a failover instead of
  reporting the OpenJev adapter class, so a switch log says which provider the user actually chose.

## 0.9.7 - 2026-12-24

### Changed

* The release workflow runs on Node 24 actions (`checkout@v7`, `setup-python@v7`, `setup-node@v7`,
  `upload-artifact@v7`, `action-gh-release@v3`), so a run no longer carries the Node 20 deprecation
  warnings; the website workflow moved with them (`upload-pages-artifact@v5`, `deploy-pages@v5`).

### Fixed

* The Kev model download test no longer races on a loaded runner: the fake response holds its first
  block until the test is listening, so the download cannot finish before its first event is read.
* The 0.9.5 changelog no longer claims the app asks Setup to refresh `jevdive-stt` and `venv`; it
  only lists them as not installed for you to install.

## 0.9.6 - 2026-12-24

### Fixed

* **The hot bar can be screenshotted again.** The idle bar used to hide the instant it lost focus, so
  pressing the screenshot shortcut (or opening any screen-capture tool) made it vanish before the
  capture. It now waits 600 ms after a blur and only hides if the focus has not come back.

## 0.9.5 - 2026-12-24

### Fixed

* **Speaking captions out loud works in the installed app.** The packaged engine was built from
  `.[voice]` alone, so an installed JevDive reported "the speaking extra is not installed" and the
  Voice & STT voice install could never finish. `packaging/build_engine.ps1` now builds from
  `.[voice,speak]` and bundles `kokoro_onnx`, `phonemizer` and `espeakng_loader` (its phoneme data
  and `espeak-ng.dll`), so the bundled engine can import Kokoro and speak.
* The two components whose version moved, the bundled `jevdive-stt` (the portable, non-AVX-512
  sidecar build) and the `venv`, show as not installed in Setup after an upgrade; installing them
  from the Setup list leaves every component green on 0.9.5.

## 0.9.4 - 2026-12-24

### Added

* **Jev with images (experimental)** on the Decision Model tab: a toggle sends the screenshot with
  every decision request - the `screen` image in the state and the `TypeSafe-Danger-Zone-Images:
  true` header TypeSafe requires - so the decision model picks each action from what is actually on
  screen. The panel says it is experimental and that images are billed as input tokens (API costs go
  up). Turning it on switches the LLM vision loop off: `llm_vision` is cleared, the LLM tab reports
  the LLM as conversational only, and a task that needs the screen goes to the decision loop, with
  the LLM left to write text and answer you.
* Typed tasks in the bar: when the microphone is off the bar shows a text box (and takes focus);
  Enter runs the task through the same path as speech. While the mic is on the bar stays out of the
  way exactly as before.
* JevDive Inference load progress: Load now shows a `Loading NN%` chip with a progress bar and the
  stage (queued, preparing, compiling, loading weights, finalizing) on the model's own card, read
  from the engine's `Loading` lifecycle fraction.
* The speech sidecar starts with the app: `jevdive-stt` comes up on the chosen model (or the first
  downloaded one) as JevDive launches and stays up; the Voice & STT tab has no Start or Stop any
  more, only a model to swap in place and a voice to pick. The mic button mutes what the sidecar
  hears without stopping it, and the in-process recorder stays closed while the sidecar is the ear.
* The local Kev decision model starts at launch when the decision chain names it and the Kev
  runtime is installed, so the Jev -> Kev fallback answers without pressing Start first.

### Fixed

* Jev (TypeSafe) now uses the key saved in Settings: the SDK only reads `TYPESAFE_API_KEY` from the
  environment, so a saved key in the credential store was never sent and every call answered 401.
  A placeholder environment value (`your_typesafe_api_key_here`) no longer counts as a key.
* The bar hid itself: a blur or the 12 s linger timer stepped an idle bar aside even when it was
  showing an answer or waiting for a typed task. Voice-driven bars still retract; a typed bar stays
  until Esc or the task runs.
* The speech sidecar could never find its model: `jevdive-stt` looked in `%LOCALAPPDATA%\JevDive`
  (the install folder) instead of `JevDiveData`, so it exited with "model is not installed" and the
  app had no ear. The sidecar now defaults to `JevDiveData` and the engine also passes
  `--models-dir <data>\models\stt` explicitly.
* The release sidecar crashed on load (`0xc000001d`): ggml tunes to the build host by default, so a
  binary built on a CI runner with AVX-512 died on CPUs without it. `stt/build.ps1` pins
  `GGML_NATIVE=OFF` so the sidecar runs on any x86-64 machine.
* `decision_fallback` defaults to `kev` again in the shipped config, so a Jev failure moves to Kev.

## 0.9.3 - 2026-12-23

### Added

* Decision Model cards use the same dot-point stat layout: every provider (API key, on this PC,
  built in) shows Model, Chain (bar at its step of the chain), Kind and Key; the local Kev cards
  show Context and VRAM as bars scaled to the biggest local model, plus Runtime and File rows.
  The provider page shows the same `settings-decision.png` and `settings-decision-models.png`
  screenshots in the README.

### Fixed

* An uncaught error or rejected promise in the Electron main process popped Electron's "A
  JavaScript error occurred in the main process" dialog and quit the app. The main process now
  logs it to `%LOCALAPPDATA%\JevDiveData\main-error.log` (and stderr) and keeps running.

## 0.9.2 - 2026-12-23

### Added

* Vision tick in the LLM tab (`llm_vision`): the red "not marked vision-capable: tick Vision for
  it in the LLM tab" line asked for a control that did not exist. The tick is now a checkbox
  under the Model field (hidden for plan providers), saved through `settings.save`, and
  `vision_state` honours it.
* "Add to chain" now sits beside "Fetch models"; the provider dropdown beside the chain is
  gone. The button adds the provider page you are on with the model its Model field shows.
  Chain entries are stored as `provider=model` in `llm_chain` and `composer.resolve_named` /
  `make_client` use that model; the chain rows show the model as well.
* Start engine: the button shows a spinner and "starting…" status, then "Active · engine X ·
  model", and the installed + recommended (vision-only) lists fill automatically.
* The Model datalist fills itself from the models downloaded through JevDive Inference when no
  custom endpoint is set; a Fetch models from a custom endpoint replaces it, and clearing the
  Base URL box falls back to the downloaded list again. Refreshes after every download.
* Progress bars and percentages: every download shows a bar and a "NN% — x of y" line on its
  own card and in the bottom-centre status line - Setup components, speech-to-text model
  downloads, Kokoro install, model downloads (Decision Model tab) and JevDive Inference pulls.
* Model cards: voice models and LLM model cards now show dot-point stats with bars scaled to
  the best model on the page (size, quant, speed, languages, license; params, size, speed,
  context, quant, license), and a streaming model's VRAM / RAM / SSD placement is shown as
  one bar per tier with its share of the model.

### Fixed

* "Say captions out loud" stayed disabled in an installed copy: Setup installed
  `jevdive[typesafe]` into the app venv, so the `speak` extra (kokoro-onnx, onnxruntime) was
  missing and the speaker never loaded. The bundled wheelhouse and the venv install now use
  `jevdive[typesafe,speak]`.
* "The voice tab could not load: Cannot set properties of null (setting 'textContent')": the
  Speaking back badge rewrote its whole `className` (dropping `speech__badge`), so the first
  refresh went through and every later one looked up an element that no longer matched and threw.
  It now toggles `badge--off` and keeps its hook class. The listening half of the panel is also
  loaded separately from Speaking back, and a missing element is reported to the console instead
  of blanking the whole tab.
* Speaking back now reads Not installed / Available / Active: Available once Kokoro is
  downloaded but "Say captions out loud" is not ticked (or the voice is not loaded yet), Active
  when the tick is on and the voice is loaded. The button says Install while the files are
  missing and "Load voice" once they are here, and starts the voice from there. Saving the tick
  or the voice in Settings announces the change, so the badge updates without reopening the tab.

## 0.9.1 - 2026-12-23

### Fixed

* The 0.9.0 installer was a 326 KB stub with no payload. Squirrel's Setup.exe embeds its payload
  through WriteZipToSetup.exe, a 32-bit helper that fails silently once the zip passes about a
  gigabyte, and 0.9.0's bundled toolchain is 1.4 GB - so the embedded zip was silently dropped and
  Setup.exe did nothing. `packaging/make_setup.ps1` (run by the forge `postMake` hook on Windows)
  now compiles `packaging/setup/Program.cs` as a 64-bit Setup stub, appends the same Squirrel
  payload Squirrel used to embed (Update.exe, the -full.nupkg, RELEASES and the icon, stored
  uncompressed), and replaces JevDiveSetup.exe with it. The stub unpacks the payload to a temp
  folder, runs `Update.exe --install .`, cleans up, and starts JevDive unless `--silent` was
  passed; the install layout (%LOCALAPPDATA%\\JevDive\\app-<version>), shortcuts, the updater and
  the data root are unchanged.
* The bundled wheelhouse comes from the interpreter the installer carries (CPython 3.11):
  the release workflow builds with Python 3.11 and `bundle.py` refuses to run on any other
  version. 0.9.0's CI wheelhouse was built by Python 3.12, so Setup's 3.11 venv refused it
  (`pillow==13.0.0 has no wheels with a matching Python implementation tag (e.g. cp311)`).

## 0.9.0 - 2026-12-23

### Added

* One installer for the whole program. JevDiveSetup.exe now carries every tool Setup installs beside
  the engine: llama-server with its CUDA runtime, `magnitude-inference`, cua-driver, uv, the
  `jevdive-stt` sidecar, a pinned Python 3.11 interpreter archive and a wheelhouse with every wheel
  `jevdive[typesafe]` needs. Setup unpacks them from the app's own resources - checksums checked at
  build time and again on unpack - so a fresh install downloads nothing. Only models (decision
  model GGUFs, speech models, Magnitude models) are still separate downloads, from inside the app,
  because they are big, optional, and chosen per machine. `packaging/bundle.py` stages the bundle
  beside the engine in `packaging/build_engine.ps1`; `Setup(bundle=...)` points the same code at a
  staged folder for tests and rehearsals.

## 0.8.1 - 2026-12-23

### Fixed

* Installing or updating with JevDiveSetup.exe no longer deletes JevDive's environment. Squirrel's
  setup empties the folder it installs into before it copies the new version in ("Install path
  already exists, burning it to the ground"), and the data root used to be that same folder
  (`%LOCALAPPDATA%\JevDive`): every installer run took the venv, `tools/` (`uv`, `llama-server`,
  `magnitude-inference`, `cua-driver`, `jevdive-stt`), every downloaded model and `setup.json`
  with it, which is why a fresh install had to download 2 GB again after each update. The Windows
  data root is `%LOCALAPPDATA%\JevDiveData`, a sibling folder the installer never touches;
  `migrate_legacy()` moves anything a packaged older version left in the old folder over once.

## 0.8.0 - 2026-12-23

### Added

* Setup installs the speech-to-text sidecar. `jevdive-stt.exe` ships beside the engine in the
  app's own resources (a `bundled` Setup component, copied to `tools/jevdive-stt/jevdive-stt.exe`),
  so a fresh install resolves `stt_sidecar.binary()` without `JEVDIVE_STT_BIN` or a PATH entry and
  the Voice & STT tab starts the sidecar straight away. The Release workflow builds the sidecar
  (cargo + cmake) before it builds the engine.
* Settings opens on the General tab; the tabs read General, Decision Model, LLM, Voice & STT.
* A version chip in the Settings footer, bottom left: `v0.8.0` and `Up to date`, or
  `Update available — v0.9.0` in the accent colour. It follows every check and install step and
  opens the update window: the update itself when one is ready, the changelogs of every release
  when this copy is current.
* `packaging/build_engine.ps1` builds the `jevdive-<version>-py3-none-any.whl` that rides beside
  the engine, and `Setup._bundled_wheel()` creates the venv from that wheel.

### Fixed

* A fresh install's Python environment failed with "there is no version of
  jevdive[typesafe]==0.7.0": Setup asked PyPI for a package JevDive never published there. It now
  installs the bundled wheel of this exact version, offline, with the `typesafe` extra.
* The update window's View on GitHub link no longer disappears when the copy is up to date.

## 0.7.0 - 2026-12-23

### Added

* An update checker in the app itself: it reads `DrGekoz/JevDive`'s GitHub releases, compares
  the newest tag with this build numerically (`0.10.0` above `0.9.9`), and says
  `Update available — v0.7.0` in the tray as soon as a release drops.
* An update window (`desktop/updates.html`, `desktop/src/updates.ts`): the newest version, the
  changelogs of every release newest-first in scrolling cards, `Update now`, `View on GitHub`,
  `Check again` and `Never show this again`. The changelog of each release is the curated
  `CHANGELOG.md` section when that version has one, GitHub's own notes otherwise; both are
  cached in `updates.json`, so the history reads without the network.
* One-click update on an installed Windows build: it downloads the release's `JevDiveSetup.exe`,
  checks it against the published `SHA256SUMS.txt`, starts the Squirrel installer detached and
  quits JevDive, so Squirrel replaces `app-<version>`, re-makes the shortcuts and launches the
  new copy.
* Checks run 5 seconds after start, then every six hours; a muted popup, or a version the
  window was already closed on, stays quiet while the tray label still names the version.
* `LOCAL_REQUESTS` (`updates.status`, `updates.check`, `updates.install`, `updates.never`) answered
  by the main process rather than the engine, so updates work with the engine down.

### Fixed

* The packaged engine shipped without `jevdive/data/stt_catalog.json`
  (`--collect-submodules jevdive` does not carry package data), which made the Voice & STT tab
  fail with `FileNotFoundError` in an installed copy; `packaging/build_engine.ps1` now also
  passes `--collect-data jevdive`.
* `stt.start` no longer fires without a chosen model: the Start button stays disabled until a
  model is picked and the click explains itself instead of the engine answering
  `model is required`.

## 0.6.0 - 2026-12-23

### Added

* The LLM tab is the vision planner: it offers only providers and models that read images.
  Presets whose default model is a vision-language model (`config.VISION_PRESETS`) are capable
  by name; a local or custom endpoint counts when its loaded model reports vision or when
  `llm_vision` is ticked for it. The tab shows one status line - `Vision: <model> reads images`,
  or the reason it cannot.
* `llm.vision` engine request (`{provider, model, capable, reason}`); `llm.status` and
  `llm.chain.set` carry the same block as `vision` and offer only image-capable chain choices.
* `composer.compose(..., image=<data URL>)` sends the instruction as OpenAI content parts
  (text + `image_url`), checks the capability of every provider in the chain, and refuses
  naming the provider rather than answering from text alone.
* `llm.compose` engine request (threaded): `instruction`, optional `context`, `image`
  and `max_tokens`; emits `llm/composing` then `llm/composed` (`text, provider, model, ms,
  switches`) or `llm/compose_error`.
* `magnitude_tab.recommendations(vision=True)` / `explore_rows(vision=True)` return only
  vision-capable catalog models, for the LLM tab's picker.
* Desktop: the two new engine channels are on the IPC allowlist, the LLM tab draws the vision
  status line, and `composed` / `compose_error` events are surfaced through the tab's notify line.
