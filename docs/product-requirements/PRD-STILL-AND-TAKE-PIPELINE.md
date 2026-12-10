---
id: PRD-STILL-AND-TAKE-PIPELINE
title: Fixed Still & Take Pipeline with Project Metaprompts and Versioned Recipes
status: implementing
version: "1.0"
owner: director
last_reviewed: 2026-12-10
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
- **REQ-PIPE-008:** `cooker check <shot>` (`preflight`) resolves and displays exact recipe, Picture slots, post-stages, assembled prompt, and open director notes before generation.

## Acceptance

- Automated:
  - `tests/test_architecture_invariants.py` (`REQ-PIPE-001`..`005`)
  - `tests/test_harness_overhaul.py` (`REQ-PIPE-005`..`008`)
  - `tests/test_hardening.py`, `tests/test_preserve.py`, `tests/test_lessons.py`
- Manual: Visual verification of live stills/takes by director eye at C5/C7.

## Constraints and dependencies

- ADRs: [0002](../architectural-decisions/0002-project-agnostic-pipeline-and-explicit-opt-in.md), [0003](../architectural-decisions/0003-project-metaprompting-and-versioned-recipes.md)
- Normative design: `DESIGN.md`

## Evidence map

- User workflow: `HOWTO.md`, `skills/film-pipeline/SKILL.md`, `skills/cooker-project-authoring/SKILL.md`
- Normative contract: `DESIGN.md`, `media_cooker/metaprompts.py`, `media_cooker/recipes.py`
- Architectural decisions: `ADR 0002`, `ADR 0003`
- Executable tests: `tests/test_architecture_invariants.py`, `tests/test_harness_overhaul.py`
