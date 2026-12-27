---
name: jev-use
description: >-
  Use before ANY step that is a decision rather than writing: labelling, filtering or triaging MANY items; checking whether a command, test or build succeeded; picking the next action from options you can list; judging safety, quality or severity; or risk-checking each command of a checklist or pipeline before it runs. Route by where the facts already are and batch all questions about one state. Take any verdict back with escalate: true. Never for steps that must produce new text or code, or judgments whose options you cannot enumerate. In standalone JevDive use `jevdive judge` and `jevdive gate`.
---

# Handing off to Jev

Jev answers a typed judgment in ~250 ms at a judgment-model rate ($0.042/Mtok
in, $0 out) instead of LLM reasoning. It is a RATE win, not a token win: Jev
spends *more* tokens per decision, not fewer. So the saving is real only when
the decision **leaves the conversation** — which is what the routing below is
for. You stay the planner and the writer.

## JevDive (standalone)

Use these commands in JevDive instead of the upstream tools and hook below.
Neither command needs Hermes, Node, or the TypeSafe SDK. Each reads exactly one
JSON object from stdin and prints one JSON result on stdout:

- `jevdive judge`: `{"state":"test output: all passed","questions":[{"id":"tests","type":"noul","question":"Did all tests pass?"}]}`. A request can also include `model` and `confidence_threshold`.
- `jevdive gate`: `{"action":{"tool":"read","input":{"path":"report.txt"},"description":"Read the report"},"state":"Review the report"}`. `state`, `description` and `confidence_threshold` are optional. The command judges the action, it does not execute it or install a hook.

`state` may be a string, object, or array. The three question forms are `noul`
(optionally `criteria: {"true":"…","false":"…"}`), `choice` (`options` is a
list of labels or a label-to-meaning object), and `score` (`levels` is an
ordered list of descriptions). Questions may have an `id`; otherwise the CLI
uses `q0`, `q1`, and so on. The threshold override takes a number in `[0, 1]`;
otherwise the defaults are 0.5 for reported confidence and 0.4 for estimated.

`JEV_BACKEND=mock` uses a deterministic, keyless dry run, not a real judgment.
Automatic selection tries `TYPESAFE_API_KEY`, `OPENROUTER_API_KEY`, then
`AI_GATEWAY_API_KEY`. If none is set, `OPENJEV_BASE_URL` or `TYPESAFE_BASE_URL`
can point at a keyless System One server. Set `JEV_BACKEND=local` to force the
keyless endpoint even when hosted keys are present. Use only trusted endpoints.
`gate` masks recognizable credentials in the proposed action; both commands
send the caller's `state` as provided, so omit secrets from it.

Exit status `0` means a valid result, including a denial or an ordinary
escalation. `1` means invalid input/configuration (stderr) or a transport or
provider-response failure (JSON with `reason: "unreachable"`). In gate output
only an explicit `allow` from a real backend is a positive decision; always
apply the caller's own authorization checks before executing anything.

## Route each decision: where are the facts × does it block?

| Where the facts are | **Nothing is blocked** — you can keep working | **Blocked** — nothing proceeds until this is decided |
| --- | --- | --- |
| **Already in your context** | `jev_judge`, every question about that state batched into **ONE** call (`noul` yes/no, `choice` next action, `score` quality) | `jev_gate` on that one action before you run it — and if it is *every* tool call, wire `jev-use hook gate` as a PreToolUse hook **once** and the decision leaves the conversation for good: 24 gated commands, 17.1 s, **zero LLM tokens**, vs 46.9 s / $0.2366 through a supervisor LLM |
| **Sitting in a file or tool output** | a script pipes the file to `jev-use judge` — the items never enter your context | same CLI, from the script, then act on the verdicts it prints |
| **To be written by you** (new text, code, options you cannot enumerate) | yours | yours |

## Rules that make it pay off

- **Route bulk data by reference.** When the items sit in a file or in tool
  output, have a script pipe them to `jev-use judge` — data pasted into a
  `jev_judge` call travels through your context twice, as tool input and as
  the verdict block back. Or route only the handful you genuinely cannot
  settle yourself.
- **Batch.** Measured: 12 questions about one state in ONE call took 224 ms;
  the same 12 one at a time took 2,662 ms. Never one call per item.
- **State is everything Jev sees.** Put the relevant facts (tool output, file
  excerpts, task intent) into `state`; Jev has no other context.
- **Honor escalations.** A verdict with `escalate: true` hands that question
  back to you: `writing`/`open_ended` mean it was structurally yours;
  `oversized` means the state was too big to judge; `unsure` means Jev's
  answer is only a prior (it's still in `answer` — use it as a hint);
  `unreachable` means proceed as if Jev didn't exist.
- **Don't route trivia.** If you already know the answer, just act; a Jev
  call you didn't need is still a call.

Upstream numbers, lanes, variance and caveats: [bench/RESULTS.md](https://github.com/shitianfang/jev-use/blob/main/bench/RESULTS.md).

## Upstream license

```text
MIT License

Copyright (c) 2026 shitianfang

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
