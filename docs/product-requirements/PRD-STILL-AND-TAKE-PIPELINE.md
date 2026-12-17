---
id: PRD-STILL-AND-TAKE-PIPELINE
title: Fixed Still & Take Pipeline with Project Metaprompts and Versioned Recipes
status: implementing
version: "1.0"
owner: director
last_reviewed: 2026-12-17
primary_users: [director, driver_agent]
supersedes: null
---

# Fixed Still & Take Pipeline with Project Metaprompts and Versioned Recipes

## Problem and outcome

Directors and agents running multi-shot generative films need a stable, predictable
pipeline whose core engine does not mutate per shot or carry hardcoded assumptions from
prior films. Project-specific prompt grammars, costume/prop recipes, and generation
parameters must be configurable through clean interfaces per project, per shot, and per
take so results remain consistent and repeatable across multiple projects.

## Users and jobs

- **Director:** When starting a new film or tuning a difficult shot, they need project
  lookdev, prompt templates, and recipe parameters isolated in project data (`project.yaml`,
  `metaprompts/`, `recipes/`, `shot.yaml`), so that fixing one shot never breaks other
  shots or corrupts another project.
- **Driver agent:** When preparing a still or take, they need `cooker check <shot>` to
  resolve and validate the exact recipe, staged image slots, parameters, and assembled
  prompt before spending GPU time.

## Success measures

- Zero project-specific identifiers, asset paths, or prompt text exist inside `media_cooker/`
  or `skills/`.
- New still/take variations are configured via YAML metaprompts, shot parameters, or
  versioned recipe JSON files without editing `media_cooker` Python code.
- Any black/flat NaN output from ComfyUI (including second-stage/detail passes) is caught
  before compositing or presentation.

## Scope

### In scope

- Explicit opt-in recipes (`still_recipe`, `when:` matchers in project `metaprompts/stills.yaml`).
- Versioned ComfyUI workflow recipes (`media_cooker/recipes/*.json` + project override `<project>/recipes/*.json`).
- Project-owned metaprompt templates with named slot interpolation and typed parameter interfaces.
- Opt-in post-stages (`still_preserve` with configurable ID matte hex color, `still_subject_pass`, `face_detail`, `take.preserve`).
- C4 blocking preview hash-locking with automatic `_history/` archiving.
- SHA-256 provenance tracking on every generated candidate.

### Out of scope

- Out-of-pipeline PIL paste-patching or frame painting on takes.
- Cloud/paid generation backends without explicit director opt-in.

## Critical journey

1. Project declares cast, style, metaprompts (`metaprompts/stills.yaml`), and optional custom recipes (`recipes/`).
2. Shot card (`shot.yaml`) specifies blocking, prompt slots, and explicit opt-in recipe/post-stage parameters.
3. `cooker check <shot>` validates all inputs, resolves recipe + prompt, and reports traps before GPU execution.
4. `cooker stills|takes <shot>` executes the frozen recipe, checks every output for void/NaN, stamps provenance, and triggers the pre-present review gate.

## Requirements

- **REQ-PIPE-001:** Core `media_cooker/` Python code and `skills/` contain zero hardcoded project names, asset paths, character descriptions, or project-specific prompt text.
- **REQ-PIPE-002:** Specialized still routes (such as multi-plate prop/costume locks) run only when explicitly declared via `still_recipe` or a project-owned `metaprompts/stills.yaml` selector; an empty-cast shot on a new project uses the standard authored pipeline by default.
- **REQ-PIPE-003:** ComfyUI graphs load from versioned recipe specs (`recipes/*.json`) with project-local override support and typed parameter slots (`steps`, `cfg`, `denoise`, `lightning`, `loras`, `size`, `images`, `mask`).
- **REQ-PIPE-004:** Project metaprompt templates (`metaprompts/stills.yaml`) assemble prompts deterministically using declared slots and parameter overrides (`recipe defaults -> project -> shot -> state`).
- **REQ-PIPE-005:** Color-keyed preserve passes (`still_preserve`, `take.preserve`) accept a configurable hex `color` (default `#00FF00`) and validate matte alignment before GPU runs.
- **REQ-PIPE-006:** Every ComfyUI output — including intermediate/Stage-2 detail passes — runs void/NaN detection before compositing; void outputs retry cleanly once or quarantine to `_void/`.
- **REQ-PIPE-007:** C4-approved blocking previews are hash-locked and archived to `blocking/_history/` before overwrite; overwriting requires `--force` or explicit blocking/camera change.
- **REQ-PIPE-008:** `cooker check <shot>` (`preflight`) resolves and displays exact recipe, sampler/workflow parameters (`workflow`, `steps`, `cfg`, `denoise`, `lightning`, `negative_prompt`), `prompt_words` (>360 bloat warning), Picture slots, board-vs-ref `exposure_check`, multi-element `denoise=1.0` risk, `retrospective` status, and open director notes before generation.
- **REQ-PIPE-009:** `blender/board.py` `setup_grey()` saves and returns a `restore()` callback for `render.engine`, `view_transform`, `look`, `exposure`, and `world.color` so grey blocking renders never leave mutated scene state behind.
- **REQ-PIPE-010:** Clean-plate two-stage subject passes (`stage1_plate` or `plate*` project recipes) load cast `subject_loras`, composite the matte-masked 3D `board_preview` actor/props onto Stage 1's room crop while preserving Stage 1's clean background underneath `mask_back`, default to `fp8`-safe 4-step Lightning (`cfg=1.0`) with automatic Lightning retry fallback and `_void/` cleanup on failure, and reject unknown `still_*` / `still_subject_pass` / `still_preserve` keys in `preflight` (`ADR 0007`).
- **REQ-PIPE-011:** Project recipes in `metaprompts/stills.yaml` may own Stage-2 topology via `subject_pass: false` (overriding any shot-level `still_subject_pass` block in both `preflight` and `generate`), load cast still LoRAs via `use_cast_loras: true`, and stage dynamic `shot_field` (e.g. unlocked `still_refine_from`), `cast_ref`, and `still_refs` image slots so steering agents can refine near-miss candidates in a single full-frame pass without mutating locked shot keys (`ADR 0008`).
- **REQ-PIPE-012:** Recipe templates expose decoupled `{identity_triggers}`, `{costume_triggers}`, `{identity_canon}`, and `{costume_canon}` slots in both `still.py` and `preflight.py`, project recipes default `face_detail` to `False` (explicit opt-in), and `face_detail()` supports `face_only: true` plus an outer-band halo guard (`max_edge_shift`) so face likeness passes never corrupt hair, costume, or background (`ADR 0010`).
- **REQ-PIPE-013:** `adapters/i2v.py` supports built-in Wan 2.2 TI2V/GGUF takes alongside LTX 2.3; `blocking.py` ships a built-in `blender/default_hook.py` fallback when a project has no custom hook; and C8 finishing provides `cooker cut` (`edit/edit.blend`, Standard view transform, declarative `cut:` cards & score audio), `cooker score` (ACE-Step 1.5 turbo instrumental scoring, keeping YuE2 untouched for songs), and `cooker deliver` (Lanczos upscale, temporal grain, linear `alimiter`+`loudnorm`, EBU R128 check).

## Acceptance

- Automated:
  - `tests/test_architecture_invariants.py` (`REQ-PIPE-001`..`005`, `REQ-PIPE-008`..`012`)
  - `tests/test_harness_overhaul.py` (`REQ-PIPE-005`..`008`)
  - `tests/test_github_issues.py`, `tests/test_finishing.py` (`REQ-PIPE-013`)
  - `tests/test_hardening.py`, `tests/test_preserve.py`, `tests/test_lessons.py`
- Manual: Visual verification of live stills/takes by director eye at C5/C7.

## Constraints and dependencies

- ADRs: [0002](../architectural-decisions/0002-project-agnostic-pipeline-and-explicit-opt-in.md), [0003](../architectural-decisions/0003-project-metaprompting-and-versioned-recipes.md), [0006](../architectural-decisions/0006-standalone-core-peer-interfaces-and-deterministic-baseline.md), [0007](../architectural-decisions/0007-blackbox-mcp-reliability-and-two-stage-safety.md)
- Normative design: `DESIGN.md`

## Evidence map

- User workflow: `HOWTO.md`, `skills/film-pipeline/SKILL.md`, `skills/cooker-project-authoring/SKILL.md`
- Normative contract: `DESIGN.md`, `media_cooker/metaprompts.py`, `media_cooker/recipes.py`, `media_cooker/preflight.py`, `media_cooker/adapters/still.py`, `blender/board.py`
- Architectural decisions: `ADR 0002`, `ADR 0003`, `ADR 0006`, `ADR 0007`
- Executable tests: `tests/test_architecture_invariants.py`, `tests/test_harness_overhaul.py`
