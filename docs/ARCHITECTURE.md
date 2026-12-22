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
  cli.py        entry point: engine, run, init, doctor
  engine.py     `jevdive engine`: JSON lines on stdin/stdout for the desktop app
  config.py     Config dataclass, provider presets, ~/.jevdive/config.json
  secrets.py    API keys in the OS keychain (keyring)
  llm.py        builds OpenAI-compatible clients
  agent.py      the see → think → act loop
  tools.py      tool schemas the model sees, and ToolBox that runs them
  safety.py     which actions need the user's review
  screen.py     capture, downscale, grid, image→screen coordinate mapping
  actions.py    Executor: mouse, keyboard, opening things
  monitor.py    call toggle hotkey, stop key pressed twice, "user moved the mouse"
  context.py    active window, selected text, focus handling
  voice.py      microphone recording and speech-to-text
  speech.py     captions said out loud, with the optional speak extra
  parakeet.py   on-device speech-to-text
  elements.py   the controls on screen, through UI Automation
desktop/src/
  main.ts       windows (bar, overlay, settings, beacon), tray, engine process
  engine.ts     starts `jevdive engine` and speaks its protocol
  ui/           the windows' scripts
```

Dependencies point one way: `engine` → `agent` → `tools` → `actions`/`screen`.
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
- typed text contains destructive shell commands, or
- `confirm_all_actions` is on.

`Executor.open` only hands `http`, `https` and `mailto` links to the browser;
other URL schemes reach arbitrary OS protocol handlers and are refused.

## Keys

API keys entered in Settings are stored with `keyring` (Windows Credential
Manager, macOS Keychain, Secret Service on Linux). Environment variables take
precedence. Keys are never written to `config.json`.

## Testing

Tests sit at the public edges:

- `Agent.run` with a scripted fake model client and a fake executor
- `ToolBox.call` with fake executor and overlay
- `safety.needs_review`, `Screenshot` mapping, `Config` load/save/resolve

Nothing in the test suite needs a display, a network or an API key.
