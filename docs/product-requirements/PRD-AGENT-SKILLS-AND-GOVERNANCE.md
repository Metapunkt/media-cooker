---
id: PRD-AGENT-SKILLS-AND-GOVERNANCE
title: Composable Agent Skills & Consistent ADR/PRD Governance
status: implementing
version: "1.0"
owner: director
last_reviewed: 2026-12-10
primary_users: [director, driver_agent]
supersedes: null
---

# Composable Agent Skills & Consistent ADR/PRD Governance

## Problem and outcome

When repeated production workflows are undocumented or mixed with project specifics inside
one coarse skill, agents improvise bespoke scripts and mutate harness code per shot —
causing churn and regressions. Media Cooker must provide focused, project-agnostic skills
that continuously improve alongside a consistent ADR + PRD governance process enforced by
automated invariant tests.

## Users and jobs

- **Director:** When architectural decisions are made or recurring issues surface, they
  need ADRs, PRDs, skills, and regression tests updated consistently so previously solved
  problems stay solved.
- **Driver / reviewer agent:** When diagnosing a failed shot, inspecting visual outputs,
  authoring project metaprompts, or changing harness architecture, they need dedicated
  skills with crisp checklists so they reach for proven patterns instead of writing new code.

## Success measures

- Every architectural boundary has an ADR in `docs/architectural-decisions/` linked from
  `docs/SYSTEM_MAP.md` and covered by `REQ-*` IDs in `docs/product-requirements/`.
- Automated tests verify documentation/index integrity and zero project hardcoding across
  `media_cooker/` and `skills/`.
- Focused skills cover pipeline execution, review gate, zoomed visual QC, root-cause
  diagnosis, project authoring, and decision recording.

## Scope

### In scope

- `docs/SYSTEM_MAP.md`, `docs/architectural-decisions/`, `docs/product-requirements/`.
- Modular, project-agnostic skills under `skills/`:
  - `film-pipeline`, `film-review`, `music-pipeline`
  - `cooker-visual-qc`, `cooker-diagnose`, `cooker-project-authoring`, `record-decision`
- Automated governance & decoupling regression tests in `tests/test_architecture_invariants.py`.

### Out of scope

- Project-specific creative logs (each project keeps its own `decisions.log` and `decisions/`).

## Critical journey

1. A recurring failure mode or architectural need arises.
2. Agent checks whether a project metaprompt/recipe (`cooker-project-authoring`) or skill refinement solves it before proposing harness code changes.
3. If an architectural or contract change is needed, agent executes `record-decision`: writes/updates ADR → updates PRD `REQ-*` & evidence map → implements code → adds/runs automated regression tests.

## Requirements

- **REQ-GOV-001:** `docs/SYSTEM_MAP.md` defines clear document ownership and the mandatory ADR + PRD update checklist.
- **REQ-GOV-002:** Every ADR in `docs/architectural-decisions/` is indexed in `docs/architectural-decisions/README.md`, and every PRD in `docs/product-requirements/` is indexed in `docs/product-requirements/README.md` with stable `REQ-*` IDs.
- **REQ-GOV-003:** `skills/record-decision/SKILL.md` provides a repeatable checklist to keep ADRs, PRDs, `DESIGN.md`, skills, and tests synchronized.
- **REQ-GOV-004:** Modular skills (`cooker-visual-qc`, `cooker-diagnose`, `cooker-project-authoring`) live under `skills/` and contain zero project-specific hardcoding.
- **REQ-GOV-005:** Automated test suite (`tests/test_architecture_invariants.py`) verifies ADR/PRD index consistency and zero project-specific leakage on every test run.

## Acceptance

- Automated: `tests/test_architecture_invariants.py` (`REQ-GOV-001`..`005`).
- Manual: Director review of ADRs and PRDs when new pipeline-wide boundaries are introduced.

## Constraints and dependencies

- ADRs: [0001](../architectural-decisions/0001-documentation-governance-and-prds.md), [0005](../architectural-decisions/0005-composable-skills-over-adhoc-scripts.md)

## Evidence map

- User workflow: `docs/SYSTEM_MAP.md`, `skills/record-decision/SKILL.md`
- Normative contract: `docs/architectural-decisions/README.md`, `docs/product-requirements/README.md`
- Architectural decisions: `ADR 0001`, `ADR 0005`
- Executable tests: `tests/test_architecture_invariants.py`
