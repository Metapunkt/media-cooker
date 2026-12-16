# Media Cooker — System Map & Documentation Governance

Primary orientation and source-of-truth hierarchy for **Media Cooker**.

## Ownership by document type

Each layer owns one question and links to the others instead of duplicating them:

| Location | Owns | Lifecycle |
| --- | --- | --- |
| `docs/SYSTEM_MAP.md` | Repository topology, source-of-truth hierarchy, governance rules | Living |
| `docs/product-requirements/` | Thin flow-level PRDs: user outcomes, scope, stable `REQ-*` IDs, acceptance links | Living until shipped; successor PRD for major scope changes |
| `docs/architectural-decisions/` | Append-only ADRs explaining **why** architectural boundaries exist | Append-only (`Accepted` → `Superseded by NNNN`) |
| `DESIGN.md` | Normative technical design of stages, gates, data model, and adapter contracts | Updated when an accepted ADR changes contracts |
| `HOWTO.md` | Operational CLI / API / Studio usage guide | Living |
| `LESSONS.md` | Hard-won empirical lessons linked to the code or skill that enforces them | Append/refine |
| `skills/` | Reusable, project-agnostic procedural playbooks for agents | Refined on every recurring friction signal |
| `recipes/` | Frozen, versioned workflow graph specifications with typed parameter slots | Versioned (`*_v1.json`, `*_v2.json`); never silently mutated in place |
| `<project>/` (e.g. `seam_allowance/production/`) | All project-specific content: `project.yaml`, `metaprompts/`, project `recipes/`, cast canons, sets, `shots/`, `decisions.log` | Project-owned |

## Non-negotiable architectural invariants

1. **Zero project hardcoding in `media_cooker`.** No film titles, character descriptions, asset paths, prompt prose, prop keywords, or magic matte colors from any single project may live inside `media_cooker/` or `skills/`. Enforced by automated regression tests.
2. **Explicit opt-in features (`ADR 0002`).** Recipes, post-stages, and project checks run only when explicitly declared in `project.yaml`, `metaprompts/`, or `shot.yaml`. Absent means off.
3. **Fixed pipeline, variable metaprompts & recipes (`ADR 0003`).** Per-project and per-shot variation enters through declarative metaprompt templates, versioned recipes, and typed parameter schemas — never by morphing engine code per shot.
4. **Fail-closed quality floor & bounded auto-reroll (`ADR 0004` / `ADR 0011`).** Unverified or errored review never presents. The director's eye/ear is the only approval authority (`may_approve` is always `false` for agents and reviewers). When director-togglable `auto_reroll` is on, steering agents get at most 2 autonomous targeted re-rolls on review holds (boards, stills, takes) before escalating failure to the director.
5. **Skills over ad-hoc scripts (`ADR 0005`).** Repeated operational patterns live in `skills/` and improve over time.
6. **Standalone core, peer interfaces & deterministic baseline (`ADR 0006` / `ADR 0007` / `ADR 0008`).** Media Cooker is a standalone application (`media_cooker.api` + `events.jsonl`) driven by peer interfaces (Blender Studio add-on + its built-in LLM Studio Chat, MCP server for IDEs/agents, CLI, and future UIs). Project baselines (`project.yaml`, `metaprompts/`, `recipes/`) are fingerprinted at `C1`, `C4` hash-locks Ring-2 sampler/pipeline keys on `shot.yaml` against out-of-band file edits, non-interactive agent shell sessions cannot impersonate `--as director`, project recipes own Stage-2 topology (`subject_pass`) and candidate refinement (`still_refine_from`), and skill/primitive/recipe/locked-key proposals (`proposals.jsonl`) may carry declarative patches applied exclusively by direct human directors via Studio, CLI (`cooker proposals --apply`), or the IDE-agnostic localhost approval UI (`approval_web.py`).

## Mandatory ADR & PRD update protocol (preventing regression)

Whenever a change introduces or alters an architectural boundary, pipeline stage, contract, CLI/API surface, or user-facing flow:

1. **Record the ADR first** under `docs/architectural-decisions/NNNN-<slug>.md` and add it to `docs/architectural-decisions/README.md` (marking any superseded ADR `Superseded by NNNN`).
2. **Update or create the relevant PRD** under `docs/product-requirements/PRD-*.md` with stable `REQ-*` IDs, acceptance links, and updated `last_reviewed` date; update `docs/product-requirements/README.md`.
3. **Link executable acceptance** — every `REQ-*` must map to automated tests in `tests/` (or explicitly note manual-only acceptance).
4. **Sync `DESIGN.md` / `HOWTO.md` / `skills/`** so operational guidance never contradicts an accepted ADR.
5. **Run the full test suite** (`unittest discover tests`), including the architectural invariant tests, before closing the work.

Use the `record-decision` skill (`skills/record-decision/SKILL.md`) to run this protocol consistently.
