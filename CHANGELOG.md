# Changelog

Newest first. Anything older than the first entry here lives in the GitHub releases
(`https://github.com/DrGekoz/JevDive/releases`) and in `docs/ARCHITECTURE.md`.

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
