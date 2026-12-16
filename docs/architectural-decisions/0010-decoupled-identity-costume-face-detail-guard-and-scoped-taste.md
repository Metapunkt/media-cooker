# ADR 0010: Decoupled Identity/Costume Slots, Opt-In Guarded Face Detail, and Shot-Scoped Taste Themes

- **Status:** Accepted
- **Date:** 2026-12-15
- **Related PRDs:** `PRD-STILL-AND-TAKE-PIPELINE.md` (`REQ-PIPE-012`), `PRD-PRE-PRESENT-REVIEW-GATE.md` (`REQ-REV-010`)

## Context

Three compounding defects caused unnecessary seed churn on medium three-quarter still shots:

1. **Fused identity and costume prompt slots:** `_resolve_unit_cast_text()` concatenated cast identity trigger/canon and costume LoRA token/garment description into single `{triggers}` and `{canon}` strings. Recipes could not lock face identity without also injecting a conflicting costume LoRA token or garment wording.
2. **Implicit, unguarded `face_detail()` on project recipes:** Project-declared recipes in `metaprompts/stills.yaml` defaulted `face_detail` to `True`, silently running a 4-step masked head inpaint with an oversized oval mask and no boundary-shift check. On three-quarter angles, `face_detail` accepted overwrites solely on InsightFace similarity even when they painted colour halos onto the background wall or drifted hair/costume.
3. **Act-wide taste theme leakage:** `review._taste_themes()` scanned all entries in `taste_memory()` — including sibling shots from the same act (`shot:1.01`, `shot:1.07`) — causing shot-specific structural gates (`taste_back_needs_face_visible_false`, `taste_plate_needs_preserve`) to fire on unrelated front-facing, plate-free shots.

## Decision

1. **Decouple identity vs. costume text slots:** Add `_resolve_unit_cast_parts()` in `media_cooker/adapters/still.py` and expose `{identity_triggers}`, `{costume_triggers}`, `{identity_canon}`, and `{costume_canon}` alongside backwards-compatible `{triggers}` and `{canon}` in both `_prepare_project_recipe()` and `preflight.py`.
2. **Explicit opt-in + guarded `face_detail()`:**
   - Project-declared recipes default `face_detail` to `False` (explicit opt-in via `face_detail: true` or dict config, consistent with ADR 0002).
   - Add `face_detail: { face_only: true, ref: ..., denoise: ..., steps: ..., cfg: ..., lightning: ..., max_edge_shift: ... }` so face likeness passes can be strictly decoupled from hair, headwear, costume, and background.
   - Add an outer-feather-band colour-shift guard (`max_edge_shift`, default `28.0`) that rejects `face_detail` overwrites introducing wall halos or bleed, and remove hardcoded lighting phrases from `face_detail` prompts.
3. **Shot-scoped structural taste themes:** `review._taste_themes(memory, project=..., shot=...)` derives structural shot gates (`back`, `plate`, and project-declared themes) strictly from the target shot's own card and shot-scoped decisions (`shot:<id>`), never from sibling shots in the same act. Global `photoreal` taste remains act/project-wide.
4. **Auto-`faceless_render` on recipe `blocking:preview` slots:** `_stage_recipe_images()` automatically runs `faceless_render()` on `blocking:preview` when `face_visible: true` (matching `_authored`, opt-out via `faceless: false` with a `preflight` warning) so custom recipes never feed a raw painted 3D doll face to Qwen and cause CG proxy tracing.

## Consequences

- Recipes can separate face/identity locking from costume/garment rendering without LoRA-token or prompt-text fights.
- Project recipes execute deterministically with zero silent post-render face overwrites unless explicitly opted in.
- Unrelated shots in the same act never suffer false-positive `back`/`plate` holds or artificial `hold_streak` escalation.

## Enforcement

- Code: `media_cooker/adapters/still.py`, `media_cooker/preflight.py`, `media_cooker/review.py`
- Tests: `tests/test_architecture_invariants.py::ArchitectureInvariantsTest::test_adr0010_decoupled_identity_costume_face_detail_guard_and_scoped_taste`
