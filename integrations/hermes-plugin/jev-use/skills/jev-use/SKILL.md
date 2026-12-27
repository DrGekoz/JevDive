---
name: jev-use
description: Use Jev for bounded judgments and proposed-action checks.
---

# Handing off to Jev

Keep planning and writing with the LLM. Use Jev when the answer is bounded: yes/no, a choice among options you can list, or a position on a scale you define. Jev does not generate text or execute actions.

## Route each decision by where the facts are and what is blocked

| Where the facts are | Nothing is blocked; you can keep working | Nothing proceeds until this is decided |
| --- | --- | --- |
| Already in context | `jev_judge`: batch every question about that state into **one** call (`noul`, `choice`, `score`). | `jev_gate` for one proposed action. Consider the optional `pre_tool_call` gate for recurring shell-command review. |
| In a file or tool output | Keep bulk data out of the conversation: in a local application/script, load and compact it and call the plugin's Python judge API. In an ordinary tool call, provide only the relevant excerpts; the tool cannot follow a file path. | Keep the check beside the data in the caller, then act on the returned verdict. For a single proposed action, pass `jev_gate` the relevant facts, not a path alone. |
| To be written by you (text, code, or options you cannot enumerate) | Do it yourself. | Do it yourself. |

## Rules

- **Batch questions that share state** in one call, not one call per item. Questions are evaluated independently against that state; none sees another answer.
- **State is everything Jev sees.** Include only the relevant observations, requested goal, and constraints. Do not send credentials or unrelated sensitive data.
- **Honor escalation.** If `escalate: true` (or the gate returns `escalate`), take the step back. Never treat uncertainty as permission. An `unsure` verdict's answer is a prior, not a decision.
- **Skip trivia.** Use deterministic code or the evidence you have when it already settles the question.

| Escalation reason | What to do |
| --- | --- |
| `writing` | The step needs new text, code, or free-form arguments. Keep it with the LLM. |
| `open_ended` | No valid bounded question was supplied, or the question ID was duplicated. Form a valid question or take over. |
| `oversized` | Compact the shared state or resolve the questions yourself. |
| `unsure` | The answer fell below its confidence threshold. Consider the prior but decide with more evidence. |
| `unreachable` | Jev was unavailable or didn't give a usable answer. Fall back to normal reasoning and authorization. |

## On Hermes

- `jev_judge` takes `state` (string or object) and a `questions` list. Pass `model` or `confidence_threshold` only when you intend to override the defaults. Confidence defaults are **0.5 reported / 0.4 estimated**.
- `jev_gate` takes `action: {tool, input, description}` (`description` optional), optional `state` and optional `confidence_threshold`. Its output is `allow`, `deny`, or `escalate`; it never runs the action. The result JSON is in the tool's `output` string.
- The optional `pre_tool_call` hook is enabled with `plugins.entries.jev-use.settings.gate_enabled`. It evaluates shell commands outside its conservative read-only fast path and vetoes only a `deny`. All other cases fall through to normal Hermes approval and safety checks. This is advisory defense in depth, not a permission grant or a sandbox.
