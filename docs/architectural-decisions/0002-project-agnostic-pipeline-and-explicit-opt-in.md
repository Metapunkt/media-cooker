# 0002 — Project-agnostic pipeline and explicit feature opt-in

- **Status:** Accepted
- **Date:** 2026-12-10
- **Area:** core architecture / pipeline boundaries

## Context

An audit of `media_cooker` after heavy shot-level churn revealed extensive *Seam Allowance*
hardcoding embedded directly in core Python modules and generic skills:

- `adapters/still.py` hardcoded `LOCKED_OUTFIT = "lookdev/outfit_hero_faceless.png"`,
  `mannequin_prompt()` (naming the bronze arch, gèlè, and àdìrẹ wrapper), `gele_plate()`
  crop coordinates, `#00FF00` as the preserve matte color, and Lola's hair/neck description
  as `_default_subject_prompt()`.
- `faceless_mannequin(unit)` implicitly hijacked **any** shot where `cast: []` and
  `face_visible: false` onto Seam Allowance's costume-plate route, causing non-Seam-Allowance
  projects to fail on ordinary empty establishing shots unless an undocumented `still_keep: true`
  escape hatch was set.
- `review.py` grepped for project proper nouns (`"outfitter"`, `"iya"`, `"abeokuta"`,
  `"native woman"`) and hardcoded `"mannequin"` / `"bronze arch"` inside generic vision prompts.
- `preflight.py`, `chat.py`, and `skills/film-pipeline/SKILL.md` repeated these project
  specifics as universal rules.

This mirrors the exact defect class documented in Synesyn ADR 0027 (*"A scenario declares
the stage features it wants"*): implicit global machinery built for one scenario silently
corrupts other scenarios and causes constant churn.

## Options considered

1. **Keep project branches guarded by `if project.name == ...` checks in engine code.**
   Still couples `media_cooker` to specific projects and requires engine edits for every new project.
2. **Strip all project specifics out of `media_cooker` and require explicit opt-in declarations
   for every recipe, post-stage, and project check.**

## Decision

Option 2.

1. **Zero project hardcoding in `media_cooker/` and `skills/`.** No project names, asset paths,
   character descriptions, costume/prop prose, or project-specific keywords may exist in
   engine code or generic skills. An automated test (`test_no_project_hardcoding_in_harness`)
   enforces this invariant on every test run.
2. **Explicit opt-in only.** A feature or specialized route runs **only** when explicitly
   declared in `project.yaml`, `<project>/metaprompts/`, or `shot.yaml`:
   - Still routes/recipes are chosen via explicit `still_recipe` (or a project-declared
     selector in `<project>/metaprompts/stills.yaml`), defaulting to the generic authored
     still pipeline. Empty `cast` + `face_visible: false` never silently triggers a
     mannequin/costume route.
   - Post-stages (`still_preserve`, `still_subject_pass`, `face_detail`, `take.preserve`)
     activate only when explicitly opted in (or enabled by project config) with typed parameters.
   - Color-keyed ID mattes accept a declared `color` hex parameter (defaulting to `#00FF00`
     as a generic chroma-key convention, never tied to a specific prop name).
   - A resolver that finds no declared feature returns nothing (`None` / `{}`) rather than
     substituting hidden project defaults.
3. **All Seam Allowance specifics live inside `seam_allowance/production/`.** Costume plates,
   mannequin recipes, Outfitter/Iya Àgbà review rubrics, and character canons move cleanly into
   `seam_allowance/production/metaprompts/` and `project.yaml`.

## Consequences

- Positive: `media_cooker` works cleanly out of the box on any film, animation, or music-video
  project without carrying artifacts from previous productions.
- Positive: Adding or changing project behavior never mutates the shared harness, stopping
  cross-shot and cross-project regressions.
- Trade-off: Projects that need specialized multi-image recipes (such as Seam Allowance's
  locked mannequin costume pass) declare them explicitly in `<project>/metaprompts/stills.yaml`.
