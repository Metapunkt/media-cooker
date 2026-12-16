# 0005 — Composable procedural skills over ad-hoc per-task scripts

- **Status:** Accepted
- **Date:** 2026-12-10
- **Area:** agent workflow / skills architecture

## Context

Media Cooker had only three coarse skill files (`film-pipeline`, `film-review`,
`music-pipeline`), and `film-pipeline` itself contained Seam Allowance-specific details.
When agents encountered recurring production tasks — diagnosing why a still failed,
inspecting full-res anatomy/limbs/hands critically, authoring a project metaprompt or
recipe, or recording architectural decisions — they lacked sharp procedural playbooks and
instead wrote bespoke Python code or edited harness modules directly.

This caused high churn, repeated mistakes (such as inspecting only upper-body crops and
overselling candidates with mangled wrists/hips), and drift between code and docs.

## Options considered

1. **Keep cramming every rule into one long `skills/film-pipeline/SKILL.md`.**
   Dilutes attention, mixes project-specific notes with generic workflow, and fails to
   trigger cleanly on specific sub-tasks.
2. **Build a modular library of focused, project-agnostic skills under `media_cooker/skills/`,
   continuously refined whenever a recurring failure mode or workflow pattern appears.**

## Decision

Option 2.

Maintain focused, composable, strictly project-agnostic skills in `media_cooker/skills/`:

| Skill | Responsibility |
| --- | --- |
| `film-pipeline` | Core stage/checkpoint orchestration (`C4`→`C7`, `status.next`, `cooker` CLI/API/MCP) |
| `film-review` | Fail-closed review gate commands, routing, verdict schema, quarantine & stop rules |
| `music-pipeline` | Music / song generation and DAW session pipeline |
| `cooker-visual-qc` | Mandatory full-res + zoomed forensic visual audit protocol (whole-body silhouette, hands/wrists/fingers, arms/legs/hips, lighting/seams, props, cast likeness, costume match) so partial wins never mask mangled anatomy |
| `cooker-diagnose` | Root-cause triage tree (*3D blocking geometry vs reference stack vs recipe/params vs prompt*) enforcing source fixes over endless mask/prompt patching |
| `cooker-project-authoring` | How to configure project metaprompts (`metaprompts/*.yaml`), versioned recipes (`recipes/*.json`), and declarative review rubrics without touching `media_cooker` code |
| `cooker-retrospective` | Two-check anti-scripting and underperforming-skill/recipe escalation protocol (`propose` -> inform director before baseline changes; see ADR 0006) |
| `record-decision` | Mandatory ADR + PRD + evidence-map + regression-test sync checklist for any architectural or contract change |

Whenever a recurring operational failure appears during production:
1. First ask whether a **project metaprompt / recipe** or a **skill improvement** solves it.
2. Edit `media_cooker` engine code **only** when a genuinely reusable, project-agnostic
   primitive is missing — and record an ADR + PRD update first.

## Consequences

- Positive: Agents reach for proven, continuously improving workflows instead of mutating
  engine code or writing throwaway scripts per shot.
- Positive: Quality checks (like zoomed hand/limb inspection) become repeatable procedures
  that improve over time across every project.
- Trade-off: Skills must be kept concise, project-agnostic, and aligned with ADRs.
