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
2. `screen_request` -> read the screen. ONLY when a screenshot is genuinely required: image work
   ("what is this image", "how can we make this image better", "give me a prompt to regenerate this
   image and make it look more X"), Blender / 3D work, anything about what is visible. Open-ended
   phrasing with unlimited variants - the intent is "this needs the pixels", not a fixed list.
   Everything else must be doable without a screenshot.
3. `chat_request` -> conversation.
4. Exact table (`commands.parse_or_answer`) -> run at once, no model. Focus the target window first
   (named app, else the window the user was in, else what the context says the request is about).
5. Fuzzy shortlist (new): score every one of the 142 actions, plus app launches, against the cleaned
   text (token-set ratio); extract a target ("in opera gx", "on chrome").
   - top score >= 0.90 and margin >= 0.10 -> run at once, no model. [Joe]
   - otherwise -> the decision model chooses from the FULL action list (step 6), not just a shortlist.
6. Decision loop: candidates = EVERY CUA action JevDive can perform (key sequences, app launches,
   window controls, type-text, plus reobserve/abstain), with the input and the context (which app
   the user means) in the state. No accessibility tree needed to have options.
7. Jev abstains or is unsure -> LLM picks an id from the same table; the guard rejects anything not
   in the catalogue; no invented actions or arguments. [Joe]
8. Still nothing / not confident -> capture a screenshot and run a NEW decision call with the image.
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
4. Full action catalogue as decision-loop candidates.
5. Screenshot escalation tier before the agent.
6. TypeSafe image 400.
7. Agent finish contract.
8. Telemetry + corpus.
