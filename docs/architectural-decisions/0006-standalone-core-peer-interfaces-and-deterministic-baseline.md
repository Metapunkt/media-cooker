# 0006 — Standalone core, peer interfaces, and deterministic baseline with proposal-gated evolution

- **Status:** Accepted
- **Date:** 2026-12-10
- **Area:** system topology / interface architecture / baseline determinism

## Context

Even after project-specific prose and recipes moved into `<project>/metaprompts/` and
`<project>/recipes/` (ADRs 0002–0005), three structural issues remained during shot
production:

1. **Interface coupling ambiguity:** Media Cooker can be driven from the Blender Studio
   add-on (which includes its own LLM Studio Chat and 3D scene tools), from an IDE or
   external agent via MCP, from the CLI, or from future UIs. Rules enforced only in one
   adapter or prompt left other interfaces inconsistent.
2. **Baseline drift during shot rendering:** Steering agents attempting to push a single
   difficult shot past review mutated project-wide `metaprompts/`, invented ad-hoc
   `recipes/*.json`, or thrashed raw sampler parameters (`still_cfg`, `still_steps`,
   `still_lightning`, `still_workflow`, `still_denoise`) per seed on `shot.yaml`, making
   Cooker's behaviour unpredictable across shots. Meanwhile, having Ring 0 (`media_cooker`
   source) open inside a film workspace exposed engine internals to production agents.
3. **Self-improvement vs. stability tension & custom-script sprawl:** Agents needed a way
   to flag repeated custom-scripting gaps and underperforming skills/recipes without live-
   mutating engine code, skills, or project metaprompts mid-shot — and needed complete
   first-class inspection/verdict tools so ad-hoc `/tmp/` Python or JSON scripts are
   unnecessary.

## Options considered

1. **OS file-permission locks (`chmod`) and `.cursorignore` rules per project.**
   Rejected: unpragmatic friction forcing users to fiddle with filesystem settings on every
   project.
2. **Allow steering agents to self-edit skills, metaprompts, and recipes live during shot
   production.**
   Rejected: destroys deterministic baseline stability; one hard shot silently alters
   behaviour for the rest of the project.
3. **Standalone Media Cooker core (`media_cooker.api` + `events.jsonl`) with peer
   interfaces (Blender Studio add-on + Studio Chat LLM, MCP server, CLI, future UIs),
   `C1` baseline fingerprinting, Ring-2 `shot_set` enforcement for agents, and a
   proposal-only evolution inbox (`proposals.jsonl`).**

## Decision

Option 3.

### 1. Standalone Application Core with Peer Interfaces
Media Cooker is a standalone application whose single source of truth is `media_cooker.api`
(exposed identically over `cooker --json` and Python) plus the append-only project event
stream (`.media-cooker/events.jsonl`):

- **Blender Studio Add-on (`blender/extensions/media_cooker/`):** Peer client interface
  invoking `cooker --project <root> --json --as "director (studio)"` and watching
  `events.jsonl`. Human panel buttons run with direct-director authority
  (`runtime.is_direct_director == True`). Its built-in Studio Chat (`media_cooker/chat.py`)
  runs its own LLM loop with live 3D viewport scene actions (`scene`, `move_object`,
  `hide_object`, `set_material`, `assign_material`, `show_camera`) while executing LLM
  pipeline tool calls (`shot_set`, `propose`) under `"director (via agent:studio-chat)"` —
  allowing normal shot-card edits while Studio holds a claim, yet blocking autonomous
  mutations of Ring-2 locked sampler/workflow keys. Verbatim human go-aheads and approvals
  in Studio Chat continue recording under `"director (studio)"`.
- **MCP Server (`cooker mcp`):** Peer interface for IDE and external agents (`agent:mcp` /
  `agent:cursor`), compatible with both `mcp 2.x` (`MCPServer`) and `mcp 1.x` (`FastMCP`).
  Can be launched globally outside any project directory and resolves `<repo>` or
  `<repo>/production/project.yaml` dynamically per call (`project=...` or `COOKER_PROJECT`).
  Serves procedural skills over MCP (`skill_list`, `skill_get`, server `instructions`) and
  provides native visual inspection (`view`, `inspect_crop`), compact hold verdicts
  (`review_verdict`), `preflight`, and `propose` / `proposals`.
- **CLI & Future Interfaces:** Terminal (`cooker`), web UIs, game-engine plugins, or DAW
  bridges sit as peers on the exact same `api.py` + `events.jsonl` contract.

### 2. Zero-Setup Mutability Rings
- **Ring 0 (Harness — `media_cooker/`, built-in `recipes/`, `skills/`):** Lives outside
  production workspaces as an installed standalone tool/MCP service; production agents
  consume skills via MCP (`skill_list` / `skill_get`) or Studio Chat rather than reading
  engine source.
- **Ring 1 (Project Baseline — `project.yaml`, `metaprompts/*.yaml`, `recipes/*.json`):**
  Automatically fingerprinted (`decisions.baseline(project)`) when `C1` (`scope="project"`)
  is approved, mirroring `C3` cast-canon hashing. Unapproved edits flip `C1` to `changed`.
- **Ring 2 (Shot Content Surface — `shots/<id>/shot.yaml`):** Non-direct-director actors
  (`not runtime.is_direct_director(by)`) calling `api.shot_set` may only edit shot-content
  keys and select named project recipes (`still_recipe`), and are refused when attempting
  to set raw sampler or workflow knobs (`still_workflow`, `still_lightning`, `still_steps`,
  `still_cfg`, `still_denoise`, `still_lora_strength`, `still_size`, `still_subject_pass`,
  `still_style`, `still_style_insert`). Human directors (`director`, `director (studio)`)
  retain full authority.

### 3. Proposal-Gated Self-Improvement & Anti-Scripting
- When a workflow requires repeated custom scripting missing from Cooker and `metaprompts/`,
  or when a skill/recipe underperforms (`>= 2` consecutive holds or `>= 3` quarantined
  candidates surfaces `retrospective_required: true` in `status` and `preflight`), agents
  follow `skills/cooker-retrospective/SKILL.md`: they **do not** mutate Ring 0 or Ring 1 in
  place, log a structured proposal via `api.propose` (`.media-cooker/proposals.jsonl`), and
  inform the director/developer before any baseline change is executed.
- First-class `preflight` diagnostics (resolved sampler params, `negative_prompt`,
  `prompt_words`, multi-element `denoise=1.0` risk, board-vs-ref `exposure_check`), compact
  fail-closed hold verdicts (`--hold` / `hold: true`), `inspect_crop`, and `blender/board.py`
  `setup_grey()` state restoration eliminate the need for ad-hoc `/tmp/` scripts.

## Consequences

- Positive: Predictable, deterministic baseline across all interfaces with zero OS or
  ignore-file fiddling per project.
- Positive: Blender Studio (panels + built-in LLM) and IDE MCP agents behave consistently
  against one shared project state and event log.
- Positive: Recurring friction and underperforming skills are captured systematically in
  `proposals.jsonl` and applied only when permitted by the developer/director.

## Enforcement

- Code: `media_cooker/decisions.py` (`baseline`), `media_cooker/gates.py` (`C1` baseline
  check), `media_cooker/api.py` (`AGENT_LOCKED_SHOT_KEYS`, `propose`, `proposals`,
  `proposal_resolve`, `skills_list`, `skill_get`, `inspect_crop`), `media_cooker/proposals.py`,
  `media_cooker/harness.py`, `media_cooker/mcp_server.py`, `media_cooker/chat.py`,
  `media_cooker/preflight.py`, `media_cooker/review.py`, `media_cooker/project.py`,
  `blender/board.py`.
- Skills: `skills/cooker-retrospective/SKILL.md`, `skills/film-pipeline/SKILL.md`,
  `skills/cooker-diagnose/SKILL.md`, `skills/film-review/SKILL.md`.
- Tests: `tests/test_architecture_invariants.py`
  (`test_c1_baseline_digest_and_ring2_shot_set_locks`,
  `test_proposals_retrospective_and_studio_chat_parity`,
  `test_compact_hold_verdict_and_strict_pass_gate`,
  `test_preflight_sampler_exposure_skills_and_board_restore`,
  `test_mcp_stdio_handshake_without_project_cwd`).

## Related PRDs

- [`PRD-AGENT-SKILLS-AND-GOVERNANCE`](../product-requirements/PRD-AGENT-SKILLS-AND-GOVERNANCE.md) (`REQ-GOV-004`, `REQ-GOV-006`..`009`)
- [`PRD-STILL-AND-TAKE-PIPELINE`](../product-requirements/PRD-STILL-AND-TAKE-PIPELINE.md) (`REQ-PIPE-008`, `REQ-PIPE-009`)
- [`PRD-PRE-PRESENT-REVIEW-GATE`](../product-requirements/PRD-PRE-PRESENT-REVIEW-GATE.md) (`REQ-REV-004`, `REQ-REV-009`)
