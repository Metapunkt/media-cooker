# Cooker Retrospective (Friction & Skill-Performance Check)

Use this skill whenever:
1. `status` or `preflight` reports **`retrospective_required: true`** (`>= 2` consecutive holds or repeated defects of the same class), **OR**
2. You find yourself needing custom Python/PIL/Blender/JSON scripting for a repeatable check, comparison, or transformation that is absent from both Media Cooker's tools and the project's `metaprompts/`.

## Core Invariant: Observe & Propose in Production — Never Mutate the Baseline Mid-Shot

Media Cooker's engine, built-in skills, and locked project metaprompts/recipes (`C1` baseline) must stay **deterministic** while rendering shots (`ADR 0006`). Agents driving production **never** rewrite `media_cooker/`, `skills/`, `metaprompts/`, or `recipes/`, and never thrash raw sampler parameters (`still_cfg`, `still_steps`, `still_lightning`, `still_workflow`, `still_denoise`) per shot.

## Two Mandatory Checks

### Check 1 — Repeated Custom-Scripting Check
Before writing any ad-hoc helper script (image stats, custom crops, graph inspection, JSON builders):
1. First check if a built-in Cooker tool already covers it (`preflight`, `review_inspect`, `inspect_crop`, compact `review_verdict` / `cooker review --hold`, `media`, `where`).
2. If the capability is genuinely missing from both Cooker and `<project>/metaprompts/`:
   - Classify where it belongs:
     - `kind="primitive"` — reusable project-agnostic CLI/MCP/API feature in Media Cooker
     - `kind="skill"` — reusable project-agnostic agent procedure in `skills/`
     - `kind="metaprompt"` or `kind="recipe"` — project-specific prompt template, rubric, or locked workflow in `<project>/metaprompts/` or `<project>/recipes/`
   - Record the proposal via `propose(kind=..., target=..., summary=..., shot=..., evidence=...)` (`cooker propose` on CLI).
   - **Inform the director/developer of what was determined and wait for permission before executing any baseline change.**

### Check 2 — Underperforming Skill or Recipe Check
When following an existing skill (`cooker-diagnose`, `cooker-visual-qc`, `film-pipeline`) or a named project `still_recipe` still produces `>= 2` consecutive holds (`retrospective_required: true`) or repeats the same defect class:
1. **Stop queuing seeds immediately.**
2. Distinguish between:
   - **Shot-content issue (Ring 2):** fixable cleanly within allowed `shot_set` content fields (`camera`, `blocking`, `framing`, `still.<state>`, `still_checks`, or switching `still_recipe` to an already-declared project recipe).
   - **Skill / recipe / harness limitation (Ring 0 or Ring 1):** e.g., an unmasked single-stage recipe systematically leaking cast references onto secondary human-shaped props or shifting camera framing toward cross-angle `still_refs`, or a diagnostic checklist missing a recurring trap.
3. If Ring 0 or Ring 1 is underperforming:
   - Record a concrete update proposal via `propose(kind="skill"|"recipe"|"metaprompt"|"primitive", ...)` naming the exact failure evidence and proposed improvement.
   - **Inform the director/developer clearly and wait for explicit approval before updating any skill, recipe, metaprompt, or harness module.**
