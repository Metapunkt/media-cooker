---
id: PRD-AGENT-SKILLS-AND-GOVERNANCE
title: Composable Agent Skills & Consistent ADR/PRD Governance
status: implementing
version: "1.0"
owner: director
last_reviewed: 2026-12-12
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
  - `cooker-visual-qc`, `cooker-diagnose`, `cooker-project-authoring`, `cooker-retrospective`, `record-decision`
- Standalone core (`media_cooker.api`) with peer interfaces (`mcp_server.py`, Blender Studio + `chat.py`, `cli.py`), `C1` baseline fingerprinting, Ring-2 `shot_set` enforcement, and proposal inbox (`proposals.py`).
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
- **REQ-GOV-004:** Modular skills (`cooker-visual-qc`, `cooker-diagnose`, `cooker-project-authoring`, `cooker-retrospective`) live under `skills/`, are served via MCP (`skill_list` / `skill_get`), and contain zero project-specific hardcoding.
- **REQ-GOV-005:** Automated test suite (`tests/test_architecture_invariants.py`) verifies ADR/PRD index consistency and zero project-specific leakage on every test run.
- **REQ-GOV-006:** Media Cooker operates as a standalone core (`media_cooker.api` + `events.jsonl`) shared across peer interfaces: Blender Studio add-on (`director (studio)`) + built-in Studio Chat LLM (`chat.py`, delegating tool mutations as `director (via agent:studio-chat)`), MCP server (`mcp_server.py`, compatible with `mcp 1.x` & `2.x`, with global zero-config `<repo>/production/project.yaml` resolution), and CLI (`cli.py`).
- **REQ-GOV-007:** Approving `C1` (`scope="project"`) records a deterministic `baseline` digest over `project.yaml`, `metaprompts/*.yaml`, and `recipes/*.json`; unapproved edits flip `C1` to `changed`.
- **REQ-GOV-008:** Non-direct-director actors (`not runtime.is_direct_director(by)`, including `agent:mcp`, `agent:cli`, and `director (via agent:studio-chat)`) calling `shot_set` are restricted to Ring-2 shot-content keys and refused when attempting to set raw sampler/workflow overrides (`still_workflow`, `still_lightning`, `still_steps`, `still_cfg`, `still_denoise`, `still_lora_strength`, `still_size`, `still_subject_pass`, `still_style`, `still_style_insert`), while human directors (`director`, `director (studio)`) retain full authority.
- **REQ-GOV-009:** Agents capture repeated custom-scripting gaps and underperforming skills/recipes (`retrospective_required` on `>=2` consecutive holds) via `propose` (`.media-cooker/proposals.jsonl`) and inform the director before any baseline update is executed.
- **REQ-GOV-010:** Every MCP tool wrapper matches `media_cooker.api` contracts (`shot_set`, `submit` with `passes` + `wait_sec`, `job` with `tail` + `wait_sec`, `review_inspect`, `decide` requiring `autopilot`), `C4` approvals hash-lock Ring-2 `LOCKED_SHOT_KEYS` on `shot.yaml` against out-of-band file edits, and non-interactive agent shell sessions cannot impersonate `--as director` (`ADR 0007`).
- **REQ-GOV-011:** `propose(...)` accepts optional validated structured patches (`shot_set`, `shot_sets`, `recipe`) and, via MCP, returns an IDE-agnostic single-use localhost `approval_url` (`127.0.0.1` + CSRF-protected POST) alongside `cooker proposals --apply <id>`. Only direct human directors (`director`, `director (studio)`, `director (web)`) may apply proposals, automatically re-stamping `C1` baseline or `C4` `shot_locked` hashes (`ADR 0008`).

## Acceptance

- Automated: `tests/test_architecture_invariants.py` (`REQ-GOV-001`..`010`).
- Manual: Director review of ADRs, PRDs, and queued proposals (`cooker proposals`) when pipeline-wide or baseline updates are permitted.

## Constraints and dependencies

- ADRs: [0001](../architectural-decisions/0001-documentation-governance-and-prds.md), [0005](../architectural-decisions/0005-composable-skills-over-adhoc-scripts.md), [0006](../architectural-decisions/0006-standalone-core-peer-interfaces-and-deterministic-baseline.md), [0007](../architectural-decisions/0007-blackbox-mcp-reliability-and-two-stage-safety.md)

## Evidence map

- User workflow: `docs/SYSTEM_MAP.md`, `skills/record-decision/SKILL.md`, `skills/cooker-retrospective/SKILL.md`
- Normative contract: `docs/architectural-decisions/README.md`, `docs/product-requirements/README.md`, `media_cooker/api.py`, `media_cooker/mcp_server.py`, `media_cooker/proposals.py`
- Architectural decisions: `ADR 0001`, `ADR 0005`, `ADR 0006`, `ADR 0007`
- Executable tests: `tests/test_architecture_invariants.py`
