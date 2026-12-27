# jev-use for Hermes

A stdlib-only Python port of [shitianfang/jev-use](https://github.com/shitianfang/jev-use). Batch yes/no, choice, and score questions with Jev, or ask it to review one proposed action. The LLM keeps planning and writing; Jev returns structured judgments and hands back uncertain cases.

## Enable

From an environment that can run Hermes, validate the plugin directory, then enable `jev-use`:

```sh
hermes plugins validate "$LOCALAPPDATA/hermes/plugins/jev-use"
hermes plugins enable jev-use
```

Start a fresh session for tool discovery. If the platform uses an explicit toolset selection, include `jev-use`. The bundled routing skill is `jev-use:jev-use`.

## Backends

The first matching row wins for each call. There is no automatic fallback between providers.

| Environment | Backend / default model |
| --- | --- |
| `JEV_BACKEND=mock` | Deterministic, keyless local mock / `jev-mock`. Not a safety classifier. |
| `TYPESAFE_API_KEY` | TypeSafe `/v1/systemone` / `jev-latest`. `TYPESAFE_BASE_URL` can override the origin. |
| `OPENROUTER_API_KEY` | OpenRouter `/api/alpha/decisions` / `typesafe/jev-latest`. |
| `AI_GATEWAY_API_KEY` | Vercel AI Gateway `/v4/ai/evaluation-model` / `typesafe-ai/jev`. |
| `TYPESAFE_BASE_URL` or `OPENJEV_BASE_URL` (no provider keys above) | Keyless local System One server / `jev-latest`. |
| None | Sendable questions escalate with `unreachable`; the plugin still loads. |

`JEV_MODEL` overrides the default for non-mock backends. An explicit `jev_judge.model` overrides it for that call. Keep API keys in the runtime environment (e.g. the active profile's `.env`); edits to that file may require the gateway to reload its process environment. To force a keyless local server, run Hermes without the competing provider keys. When set with `TYPESAFE_API_KEY`, `TYPESAFE_BASE_URL` is a credential destination: use a trusted host and HTTPS unless you are connecting locally.

## Tools

`jev_judge` input:

```json
{
  "state": {"test_exit_code": 0, "failed": 0},
  "questions": [
    {"id": "passed", "type": "noul", "question": "Did the tests pass?"},
    {"id": "next", "type": "choice", "question": "Which next step is supported?", "options": ["continue", "investigate"]}
  ]
}
```

One verdict per input in order: `noul` gives P(yes), `choice` gives an offered label, and `score` gives a possibly fractional level index with a legend. The result includes `backend`, `model`, `latencyMs`, and `escalated` (whether any verdict handed back). `confidenceFrom` is present when confidence was measured or estimated. Without an override, confidence below **0.5 reported / 0.4 estimated** escalates. Unavailable backends escalate sendable questions without overwriting questions already screened out.

`jev_gate` input:

```json
{
  "action": {"tool": "terminal", "input": {"command": "python -m compileall src"}, "description": "Check module syntax"},
  "state": {"goal": "Check a local checkout"}
}
```

The result is `decision: allow | deny | escalate`, with `confidence`, `backend`, and escalation details when applicable. Both tools wrap their result JSON string in Hermes' `success` / `output` / `error` envelope. `success: true` can contain an escalated verdict; it does not mean permission to act.

## Optional shell review

Disabled by default. To opt in, set this in the active Hermes profile configuration:

```yaml
plugins:
  entries:
    jev-use:
      settings:
        gate_enabled: true
```

The hook reviews recognized shell tools with a string `command`. A conservative fast path skips simple read-only invocations; compound commands and unfamiliar switches go to Jev. An explicit `deny` vetoes the call; `allow`, `escalate`, failures, and a missed hook deadline fall through to Hermes' normal security policy. This is not an authorization boundary. Do not enable the hook with the mock backend in production.

With a hosted backend, judged state and proposed commands are sent to the selected provider. Gate action fields use best-effort credential masking; caller-supplied `state` and `jev_judge` inputs are sent as provided. Do not include secrets or confidential data in these fields, or enable hosted shell review where command contents must remain local.

## Development

Run `python -m pytest tests/test_jevuse.py` from this directory. The suite uses fixtures and mocked transports; production provider compatibility and live Hermes hook behavior should be checked separately. The Python entry points are `jevuse.judge`, `jevuse.gate`, `jevuse.create_backend`, and builders `jevuse.check`, `jevuse.pick`, `jevuse.rate`.

Based on the upstream MIT-licensed project; see [LICENSE](LICENSE) and [CHANGELOG](CHANGELOG.md).
