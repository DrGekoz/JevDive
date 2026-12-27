# CUA text-entry failure: diagnosis and integration boundary

## Reproduction

- The recorded `Search elon musk` utterance was not found verbatim in the retained decision traces. `decision-20261227-155524.jsonl` is a separate comparable failure: “Make a new tab” got only `type-text`, `reobserve`, and `abstain`; Jev abstained without dispatch. `~/.jevdive/logs/jevdive.log` records image rejection followed by a text-only retry on that run. These are not a trace of the reported search.
- A read-only probe of the installed CUA driver against the live Opera GX process (`list_windows`, then `get_window_state` for that exact HWND) returned zero elements, `elements_complete=false` and `chromium_occluded_possibly_stale`. An exact-window screenshot returned a capture ID, but `parse_visual_regions` refused because the optional `cua-perception` extension is not installed. Seeing the tool in `tools/list` does not prove availability.
- An offline regression reproduced the unsafe dispatch with the exact search phrase and the zero-element observation: the model selected the offered `type-text`; the runner sent `{pid, window_id, text: "elon musk", delivery_mode: "background"}` without an `element_token` or point. The mocked Driver matched the upstream no-op result and the loop could not verify it. No browser changes were made during diagnosis.

## Ranked causes

1. **Ungrounded typing:** The old `DecisionRunner._type_text` sent to a window, not a field. Driver's Windows background WM_CHAR route depends on an already-focused child. This was reproduced offline.
2. **Unavailable AX grounding:** live CUA read reported Opera occluded with zero usable tokens. This was reproduced read-only, not linked to the exact historical run.
3. **Wrong postcondition:** `window_changed` compares labels; an actual value edit in an unchanged edit control is invisible, and an unrelated label change can be counted as successful typing.
4. **Premature task completion:** the old runner stops after the first verified effect, even if it only focused the field. A multi-action task needs a separate completion decision.
5. **Wrong HWND:** the engine chooses a title/remembered window before consulting the model. There is no historical proof this selected the wrong window for the reported utterance.
6. **Image dropped:** TypeSafe rejected the image and retried text-only in the comparable trace; that cannot add any grounded field.
7. **Screenshot-agent route:** the legacy executor can also type with no explicit field; it is not proof of which path the exact utterance took.
8. **Schema ambiguity:** the old runner can pick `set_value` but sends `text`; published Driver schema requires `value`.
9. **Allow denial or tab/key choice:** possible in principle; not necessary for the reproduced no-op.
10. **Speech/routing miss:** the report says the expression was understood, and the offline repro bypasses STT entirely.

## Integration

- The native arm of CUA's jev-use (`libs/cua-driver/examples/jev-use/python/sources.py`, `NativeAccessibilitySource.type_text`) binds a write to an observed native token. Its `run_native.py` re-observes and checks a separate postcondition. JevDive adapts those patterns in `decision/text_entry.py` and wires them into `decision/runner.py` without a Hermes dependency.
- The runner offers `type:<control.id>` from the current observation. Jev and escalation get only the public candidate ID, description and field label/state, not the tool, token or PID. The frozen row and `TextEntry.arguments(approved_text)` supply the target and the reviewed text after approval. `TextEntry.verified` checks for the exact approved value on the same control after a new observation. A focus click is described as focus and cannot complete the task. The legacy unbound row survives only for a complete, non-degraded, non-truncated observation with no text inputs.
- When CUA reports `chromium_occluded_possibly_stale` and advertises `bring_to_front`, `reveal_target` binds a single `reveal-window` action to the observed window. The runner asks Allow, discards the stale observation and checks recovery on the next observation. Reveal is not task completion. Upstream `VisualRegionSource.click` can act on an exact capture if optional perception is installed, but that source does not support text entry. Driver-managed DOM refs can address page fields, not browser chrome. Neither is added by this patch.
- Offline tests exercise the closed candidate table, Allow, same-control readback, focus-only handling and fresh observation after reveal. The live Opera probe was read-only. It does not establish that a revealed Opera window will expose an editable field or that an end-to-end search submits successfully.
