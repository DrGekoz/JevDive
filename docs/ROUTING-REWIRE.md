# Routing rewire - one router, fuzzy shortlist, verified execution

Design agreed 2026-12-27 (Joe's answers + his ordering, same day).

## Why

- Typed input runs the modelless table, the spoken path does not (`_stt_event` never calls `quick()`).
- The table matches the WHOLE sentence by regex; "new tab in opera gx" misses while "new tab" hits.
- The decision loop only offers accessibility-tree controls. A Chromium window with an empty tree
  offers zero actions, so Jev can only abstain and the LLM escalation inherits the same empty table.
- `decision_images=True` sends an image every step; TypeSafe answers 400 and the adapter retries
  text-only, so every step pays ~200-350 ms and Jev never sees the screen.
- The screenshot agent treats "no tool calls" as `answer = turn.content or "Done."`, so a model that
  says nothing useful still ends the task as if it had acted.
- A table action like "new tab" presses ctrl+T on whatever is foreground: the target window has to
  be focused first, from the app named in the request or the app the conversation is about.

## Order (Joe, 2026-12-27)

    prompt -> screen -> chat -> exact table -> fuzzy shortlist -> decision loop -> agent

`run_task` and `_stt_event` both call one `route.classify(text, cfg)`.

1. `prompt_request` -> prompt writer (types the prompt into the app, v0.10.1).
2. `chat_request` -> conversation.
   There is no rule-based screenshot gate. Whether a request needs vision is decided by the fuzzy
   scorer plus the decision model (Joe, 27 Dec): the model is offered a first-class
   `look-at-screen` action next to the CUA actions, and picking it escalates to the
   screenshot-augmented decision call in step 8. So image work ("what is this image", "how can we
   make this image better", "give me a prompt to regenerate this image ...") and Blender asks take
   that route because the model chose it, not because a phrase list matched; routine tasks stay
   text-only because the model never asks for the image.
4. Exact table (`commands.parse_or_answer`) -> run at once, no model. Focus the target window first
   (named app, else the window the user was in, else what the context says the request is about).
5. Fuzzy shortlist (new): score every one of the 142 actions, plus app launches, against the cleaned
   text (token-set ratio); extract a target ("in opera gx", "on chrome").
   - top score >= 0.90 and margin >= 0.10 -> run at once, no model. [Joe]
   - otherwise -> the decision model chooses from the FULL action list (step 6), not just a shortlist.
6. Decision loop: candidates = EVERY CUA action JevDive can perform (key sequences, app launches,
   window controls, type-text) plus `look-at-screen`, `reobserve`, `abstain`, with the input and
   the context (which app the user means) in the state. No accessibility tree needed to have
   options, and no screenshot is taken unless the model asks for it.
7. Jev abstains or is unsure -> LLM picks an id from the same table; the guard rejects anything not
   in the catalogue; no invented actions or arguments. [Joe]
8. `look-at-screen` (or a second-stage call when the text-only answer has no confident id) ->
   capture the screenshot and run a NEW decision call with the image, same catalogue.
9. Still nothing -> the screenshot agent. [Joe]
10. Execution: focus the target window, verify it is foreground, run the steps. [Joe]
11. Verify: window title or accessibility-tree diff counts as success; one retry; then the next
    ranked candidate (alternate route), then the LLM. [Joe]
12. Agent: "no tool call" is not Done - require an explicit finish or an action; a zero-action answer
    is a failure and escalates.

## decision_images

Keep it on; fix the request. Probe the exact 400 body, then fix the header/format the SDK sends
(`TypeSafe-Danger-Zone-Images` + `Image` payload) until the first request returns 200 with the image.

## Telemetry

Every input logs: text hash, route, fuzzy score, candidate ids, chosen id, latency, outcome.
Misses become a regression corpus of phrasings (`tests/test_routing_corpus.py`).

## Order of work

1. Shared classify() for typed + spoken (fixes the voice gap).
2. Target focus: named app, else context (which window the conversation is about).
3. Fuzzy shortlist + target extraction.
4. Full action catalogue as decision-loop candidates, `look-at-screen` among them.
5. Screenshot decision call when the model picks `look-at-screen`, before the agent.
6. TypeSafe image 400.
7. Agent finish contract.
8. Telemetry + corpus.

## "Respond to my second agent" - compose from the screen, type, wait for send (Joe, 27 Dec)

A request that answers another agent is its own flow, and it is the clearest case where the model
asks for the screenshot:

1. **Find the box.** "my second agent", "the telegram agent", the codex window - the model reads
   the screen: which windows / panes are agent TUI boxes (codex, claude, opencode, ChatGPT, Gemini
   CLI, any terminal pane under a mux layout such as Lemonade, Windows Terminal tabs or quads),
   which is second, which one is in Telegram. It reads what each agent last said. A terminal pane
   counts as an agent only if the TUI running in it is one; plain shells do not.
2. **Compose.** The reply comes from the agent's on-screen context (what it said, what it asked)
   plus Joe's instruction. The composer produces literal text only - it never acts.
3. **Type, do not send.** The text is typed into the agent's input box and Enter is NOT pressed.
   The bar says where it went ("Typed into the second agent - say send").
4. **What happens next is a decision, not a phrase list.** While a reply sits typed in the box,
   the next utterance goes to the decision model with a closed candidate table and the state
   (the typed text, the agent's context, the instruction that produced it):
   - `send` - Enter once ("send", "go", "yeah that's good", "looks good", or whatever else reads
     as approval in context);
   - `adapt` - the same prompt refactored with the new instruction ("add X as well", "make it
     shorter", "mention the deadline") - re-compose from the original context + everything said
     since, clear the box, retype;
   - `retry` - a fresh attempt at the same ask ("try again", "that's not right", "do it
     differently"), also re-composed;
   - `cancel` - backspace the whole prompt out of the box and drop the pending state ("no",
     "forget it", "nevermind");
   - `wrong-box` - re-read the screen, pick the right box, clear the wrong one, retype there;
   - `hold` - not about this reply at all: leave it typed and answer the new thing;
   - `edit` - an explicit replacement text the user dictated.
   The model picks the id from the table (guard-checked, no invented arguments); the composer
   produces only the literal text for `adapt`/`retry`/`edit`. Enter is its own gated action and
   is armed only once the typed text is verified present. Silence expires the state.

## Implementation status (shipped in v0.11.0)

- One router: `route.classify` in `_route_input`, called by `run_task` and by `_stt_event`.
- Screen is conditional: no rule-based gate; `look-at-screen` is a first-class decision candidate and
  the screenshot rides every decision only because `decision_images` is on, with a one-shot
  screenshot re-ask (`screen_retry`) when a text-only answer abstains.
- Full action list: `DecisionRunner.candidates(..., wide=True)` offers every offerable cua-driver
  tool the argument parser can bind, every key sequence in the commands table and every app the
  goal names - the shortlist (24 rows) is re-asked against it on the first abstain or low-confidence
  pick (`phase: full_table`, once per run). Wire ceiling raised: `MAX_CANDIDATES` 32 -> 128,
  `MAX_INPUT_BYTES` 64 KiB -> 256 KiB. The table is still closed: ActionGuard approves only offered
  ids and the runner owns every argument.
- The 21 withheld driver tools (script/session/cursor-admin) stay out of the catalogue by design.
- TypeSafe images fixed: the provider refuses any edge outside 280..1568 px (`400 Invalid image
  dimensions`). `decision/screen_image.py` fits each capture into that window (scale down, pad the
  short side, never stretch); a real 1920x1080 desktop capture now returns 200 with the image sent.
- Target window: `_decision_target` scores window titles against the goal's words, then the window
  remembered at summon time, then the foreground window; `_focus_route_target` does the same for
  the exact/fuzzy table paths.
- Agent is the last fallback: `abstained`/`error` with `fallback=agent` only after the screenshot
  re-ask and the LLM escalation both declined.
