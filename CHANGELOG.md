# Changelog

Newest first. Anything older than the first entry here lives in the GitHub releases
(`https://github.com/DrGekoz/JevDive/releases`) and in `docs/ARCHITECTURE.md`.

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
