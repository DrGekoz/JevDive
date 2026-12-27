# CUA text-entry failure: diagnosis and integration boundary

## Reproduction

- The recorded `Search elon musk` utterance was not found verbatim in the retained decision traces. `decision-20261227-155524.jsonl` is a separate comparable failure: “Make a new tab” got only `type-text`, `reobserve`, and `abstain`; Jev abstained without dispatch. `~/.jevdive/logs/jevdive.log` records image rejection followed by a text-only retry on that run. These are not a trace of the reported search.
- A read-only probe of the installed CUA driver against the live Opera GX process (`list_windows`, then `get_window_state` for that exact HWND) returned zero elements, `elements_complete=false` and `chromium_occluded_possibly_stale`. An exact-window screenshot returned a capture ID, but `parse_visual_regions` refused because the optional `cua-perception` extension is not installed. Seeing the tool in `tools/list` does not prove availability.
- An offline regression reproduced the unsafe dispatch with the exact search phrase and the zero-element observation: the model selected the offered `type-text`; the runner sent `{pid, window_id, text: "elon musk", delivery_mode: "background"}` without an `element_token` or point. The mocked Driver matched the upstream no-op result and the loop could not verify it. No browser changes were made during diagnosis.

## Ranked causes

1. **Ungrounded typing:** `DecisionRunner._type_text` sends to a window, not a field. Driver's Windows background WM_CHAR route depends on an already-focused child. This was reproduced offline.
2. **Unavailable AX grounding:** live CUA read reported Opera occluded with zero usable tokens. This was reproduced read-only, not linked to the exact historical run.
3. **Wrong postcondition:** `window_changed` compares labels; an actual value edit in an unchanged edit control is invisible, and an unrelated label change can be counted as successful typing.
4. **Premature task completion:** the old runner stops after the first verified effect, even if it only focused the field. A multi-action task needs a separate completion decision.
5. **Wrong HWND:** the engine chooses a title/remembered window before consulting the model. There is no historical proof this selected the wrong window for the reported utterance.
6. **Image dropped:** TypeSafe rejected the image and retried text-only in the comparable trace; that cannot add any grounded field.
7. **Screenshot-agent route:** the legacy executor can also type with no explicit field; it is not proof of which path the exact utterance took.
8. **Schema ambiguity:** the old runner can pick `set_value` but sends `text`; published Driver schema requires `value`.
9. **Allow denial or tab/key choice:** possible in principle; not necessary for the reproduced no-op.
10. **Speech/routing miss:** the report says the expression was understood, and the offline repro bypasses STT entirely.

## Reuse and handoff

- The native arm of CUA's jev-use (`libs/cua-driver/examples/jev-use/python/sources.py: NativeAccessibilitySource.type_text`, plus `run_native.py`'s reobservation and separate oracle) is the reference. `decision/text_entry.py` adapts binding to JevDive's editable Allow: place only `TextEntry.id`, description and state in the model request. Keep exact tool, scope and token in the frozen row, then add the approved text after `ActionGuard.approve`. Reobserve for `TextEntry.verified`; do not count incidental changes. Existing native role and token policy is reused. The Hermes plug-in is a decision-judgment protocol, not this driver's executor.
- Integrate with `DecisionRunner.candidates` and its dispatcher: replace the unbound `type-text` row, correctly describe a text-field click as focus, use `TextEntry.target_arguments()` to freeze scope, then `TextEntry.arguments(approved_text)` for dispatch. Don't return a verified task after a partial focus or input effect. Keep Return separate, scoped and Allow-gated when it can submit; an agent draft must not submit before a later user affirmative. Existing composer tests intentionally pin the old unbound behavior and should be converted to real edit-field fixtures when merging this change.
- For the exact `chromium_occluded_possibly_stale` observation, `reveal_target` grounds a model-selectable, Allow-gated `bring_to_front` for that exact PID/HWND. Its completion is evidence of window recovery only. Observe again; never reuse occluded tokens. If the revealed UIA tree remains empty, use the existing `decision/regions.py` validator plus upstream `VisualRegionSource.click` on the exact capture if perception is available. That upstream visual source does **not** offer `type_text`; the managed Windows `type_text` point form does not accept `capture_id`, so do not pretend a visual-only selection produced a safe field write. A connected, driver-managed browser can use its DOM refs, which cannot address browser chrome. Otherwise report the missing grounded field instead of blindly typing.
- Risk order for this fix: (1) exact native binding and value proof (local to text; preferred), (2) consented reveal and fresh UIA (visible focus change), (3) capture-validated visual focus (optional installation and no visual type oracle), (4) driver-managed DOM (separate browser lifecycle, not omnibox), (5) shortcuts/blind global typing (wrong-target and accidental-submit risk; not a replacement).

This change supplies the tested candidate/binding layer; the active runner and engine files are shared with the parallel routing and screenshot changes. Do not mark the search workflow fixed until the dispatcher consumes the new rows, the empty-tree regression passes through the whole loop, and the result is verified on a real exact browser target.
