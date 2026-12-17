---
id: PRD-PRE-PRESENT-REVIEW-GATE
title: Fail-Closed Pre-Present Review Gate & Declarative Project Rubrics
status: implementing
version: "1.0"
owner: director
last_reviewed: 2026-12-17
primary_users: [director, driver_agent, reviewer_agent]
supersedes: null
---

# Fail-Closed Pre-Present Review Gate & Declarative Project Rubrics

## Problem and outcome

Directors waste time reviewing obviously broken stills and takes (wrong pose, 3D proxy
paint-overs, corrupted locked prints, mangled hands/limbs, duplicate props, or
unaddressed rejections) when gates fail open or rely on weak models. Cooker must enforce
a fail-closed quality floor before any contact sheet is presented, using deterministic
checks plus vision inspection driven by project-declared rubrics — while never
self-approving on the director's behalf.

## Users and jobs

- **Director:** When reviewing C5 stills or C7 takes, they need only verified, defect-free
  candidates on the contact sheet so their eye/ear focuses on creative taste rather than
  catching broken renders.
- **Steering vision agent:** When evaluating a candidate, they need exact full-res images
  (including zoomed preserve crops and 1:1 subject comparison strips), open director notes,
  and a strict SHA-256-bound verdict contract so nothing is glossed over.

## Success measures

- `reviewer` defaults ON and fails closed (`may_present=false`) whenever vision is
  missing, errored, or flags any defect.
- Project-specific visual rules and thresholds live in `<project>/metaprompts/review.yaml`,
  not hardcoded inside `review.py`.
- Failing candidates are quarantined to `_failed_gate/`; consecutive holds enforce
  1-seed probing and a 2-hold stop rule.

## Scope

### In scope

- Provider-agnostic vision routing (`auto`: steering agent → API → Ollama → hold).
- SHA-256-bound structured verdicts (`inspect_required` → `review --verdict` / MCP `review_verdict`).
- Deterministic guards: provenance SHA-256, latest ≤4 cap, global & tile-median board MAD,
  layout correlation, subject-region proxy MAD, 1:1 subject comparison strips, `face_visible: false`
  lock, color-keyed preserve matte IoU/MAD/seam checks.
- Declarative project review rubrics, taste-theme rules, and threshold overrides (`metaprompts/review.yaml`).
- Quarantine (`_failed_gate/`), hold isolation (`_hold/`), 1-seed probe after hold, 2-hold stop rule.

### Out of scope

- Automated approval of C4/C5/C6/C7 checkpoints (`may_approve` is always `false`).

## Critical journey

1. `cooker stills|takes <shot>` finishes generation and invokes `review.after_generation()`.
2. Deterministic guards run first; failing candidates immediately quarantine to `_failed_gate/`.
3. Remaining candidates route to vision (`auto`: steering agent returns `inspect_required`, exit 6).
4. Agent inspects all full-res images + zoomed crops (`skills/cooker-visual-qc/SKILL.md`) and submits structured verdict.
5. Cooker validates verdict schema + SHA-256, quarantines failures, builds the contact sheet only for passing candidates (`action: present`), or holds (`action: hold`) and enforces 1-seed / 2-hold stop rules.

## Requirements

- **REQ-REV-001:** Reviewer defaults ON (`director`-only toggle to disable) and fails closed on missing/errored vision or any defect string.
- **REQ-REV-002:** `may_approve` is always `false`; only direct director calls may record checkpoint approvals (`runtime.py`).
- **REQ-REV-003:** `auto` vision routing follows `steering agent -> API -> local Ollama -> hold`; steering-agent mode returns `inspect_required` (exit 6) with exact image paths and required verdict schema.
- **REQ-REV-004:** Passing steering-agent verdicts (`fit_to_show: true`) strictly require SHA-256 match, literal observation notes (`>=10` chars), split `character_likeness_ok` and `costume_match_ok` when a cast ref exists, and every `still_checks` answer; failing candidates additionally support compact fail-closed hold verdicts (`{"file": "s105", "hold": true, "defects": [...]}` / `cooker review <shot> --hold`) without requiring verbose JSON files.
- **REQ-REV-005:** Deterministic checks catch thin 3D proxy paint-overs (`subject_mad`), tampered/untracked files (provenance SHA-256), and bad preserve seams, generating 1:1 `subject_compare` and zoomed `preserve_crop` strips automatically.
- **REQ-REV-006:** Project-specific taste-theme rules, vision rubric addenda, preserve matte hex color, and metric threshold overrides load from `<project>/metaprompts/review.yaml` (or `project.yaml` `review:`), with zero project keywords hardcoded in `review.py`.
- **REQ-REV-007:** Failing candidates quarantine to `_failed_gate/`; held runs enforce a 1-seed probe on the next run and halt after 2 consecutive holds without a director note.
- **REQ-REV-008:** C7 takes run the same fail-closed gate across all 5 extracted strip frames (`0%..100%`).
- **REQ-REV-009:** `api.inspect_crop` (and MCP `inspect_crop` / `view`) provides built-in 1:1 crop and side-by-side `compare_to` inspection strictly confined inside `project.root` (eliminating ad-hoc `/tmp/` PIL scripts), while `review.py` promotes only active open director notes into `objectives` so `.media-cooker/reviews/<shot>.json` stays compact.
- **REQ-REV-010:** `_taste_themes()` scopes shot-specific structural gates (`back`, `plate`, and project-declared themes) strictly to the target shot's card and shot-scoped decisions so sibling shots in the same act never cause false-positive holds (`ADR 0010`).
- **REQ-REV-011:** Director-togglable `auto_reroll` (`state.json`, CLI `auto-reroll on|off`, Blender Studio Shot panel toggle, MCP `auto_reroll`) allows steering agents up to 2 autonomous targeted re-rolls (`AUTO_REROLL_MAX = 2`) on review holds across boards (`C4`), stills (`C5`), and takes (`C7`), surfacing `auto_reroll` budget metadata on review reports and presenting the failure to the director only after both re-rolls fail (or immediately when toggled off) (`ADR 0011`).
- **REQ-REV-012:** Deterministic review catches grey-clay 3D stand-in survival against C4 `grey.png` and washed-out/near-black C7 take strip frames; `skills/cooker-critic/SKILL.md` defines the independent read-only Critic subagent contract (preserving `prescription` on hold verdicts); and `vision.model_tier_warning()` / `preflight.py` warns when a sub-frontier local Ollama VLM is configured.

## Acceptance

- Automated:
  - `tests/test_architecture_invariants.py` (`REQ-REV-004`, `REQ-REV-006`, `REQ-REV-009`..`011`)
  - `tests/test_github_issues.py` (`REQ-REV-012`)
  - `tests/test_harness_overhaul.py` (`REQ-REV-001`..`008`)
  - `tests/test_hardening.py`, `tests/test_agency.py`
- Manual: Steering-agent full-res + zoomed anatomy QC (`skills/cooker-visual-qc/SKILL.md`) and director review.

## Constraints and dependencies

- ADRs: [0002](../architectural-decisions/0002-project-agnostic-pipeline-and-explicit-opt-in.md), [0004](../architectural-decisions/0004-fail-closed-reviewer-and-declarative-checks.md), [0006](../architectural-decisions/0006-standalone-core-peer-interfaces-and-deterministic-baseline.md)
- Normative design: `DESIGN.md`, `skills/film-review/SKILL.md`

## Evidence map

- User workflow: `skills/film-review/SKILL.md`, `skills/cooker-visual-qc/SKILL.md`
- Normative contract: `media_cooker/review.py`, `media_cooker/vision.py`, `media_cooker/metaprompts.py`, `media_cooker/api.py`
- Architectural decisions: `ADR 0002`, `ADR 0004`, `ADR 0006`
- Executable tests: `tests/test_harness_overhaul.py`, `tests/test_architecture_invariants.py`, `tests/test_hardening.py`
