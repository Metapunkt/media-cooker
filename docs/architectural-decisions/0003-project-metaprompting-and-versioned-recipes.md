# 0003 — Project-owned metaprompting and versioned workflow recipes

- **Status:** Accepted
- **Date:** 2026-12-10
- **Area:** generation pipeline / extensibility

## Context

In `DESIGN.md` §6, Media Cooker intended to separate fixed execution mechanics from
frozen, versioned ComfyUI graph files (`recipes/`). In practice, graph construction,
prompt assembly, and parameter tuning all accumulated inside `adapters/still.py` (growing
to 1,089 lines). Whenever a shot needed a different conditioning stack, masking mode, crop,
or prompt framing, Python code inside `adapters/still.py` was rewritten live — creating
churn, breaking previously working behavior, and violating deterministic repeatability.

In ScenSyn (`Metapunkt/Synesyn`), the synthesis engine stays fixed as a deterministic
pipeline while each scenario supplies its own layered metaprompt configuration and opts
into declared capabilities through a stable parameter interface.

## Options considered

1. **Continue adding ad-hoc `if` branches and optional YAML keys inside `adapters/still.py`.**
   Causes unbounded adapter bloat and regressions across shots.
2. **Require every shot to hand-export a raw ComfyUI workflow JSON.**
   Too heavyweight for routine shots and duplicates common graph wiring.
3. **Separate the fixed pipeline runner from (a) versioned workflow recipes with typed
   parameter schemas, and (b) project-owned metaprompt templates (`metaprompts/*.yaml`).**

## Decision

Option 3.

### 1. Versioned workflow recipes (`recipes/` + `<project>/recipes/`)
- ComfyUI graph builders are declared as versioned recipe specifications (`recipes/*.json`)
  with explicit parameter schemas (`steps`, `cfg`, `denoise`, `lightning`, `loras`, `size`,
  `images`, `mask`, `models`).
- Resolution order: `<project>/recipes/<name>.json` overrides built-in
  `media_cooker/recipes/<name>.json`, allowing a project to adopt a custom workflow without
  modifying `media_cooker` Python code.
- Built-in core recipes are frozen and versioned (`qwen_edit_v1`, `qwen_masked_inpaint_v1`).
  Incompatible changes create `*_v2` rather than mutating `*_v1` silently.
- Every ComfyUI output — including intermediate or second-stage passes (`subject_detail`,
  `face_detail`) — passes through deterministic void/NaN checking before compositing or
  saving.

### 2. Project-owned metaprompting (`metaprompts/stills.yaml`, `takes.yaml`, `review.yaml`)
- `media_cooker/metaprompts.py` provides a fixed, deterministic template assembler and
  parameter resolver.
- Projects declare reusable named templates, default recipes, optional automatic matchers
  (`when:` rules scoped strictly inside the project's own YAML), and exposed parameter
  interfaces per project, shot, or state:
  - **`metaprompts/stills.yaml`**: named still recipes (e.g., `locked_mannequin`,
    `clean_plate_subject`), image-slot definitions (including declarative reference crops),
    prompt templates with named slots (`{triggers}`, `{picture1}`, `{cast_canon}`,
    `{costume}`, `{framing}`, `{picture}`, `{unit_prompt}`, `{style}`, `{params.*}`),
    and allowed overridable parameters.
  - **`metaprompts/review.yaml`**: project review rubrics, canon prop invariants,
    taste-theme keyword rules, ID matte color, and deterministic metric thresholds.
- When a project provides no `metaprompts/` folder, `media_cooker` falls back to minimal,
  strictly generic defaults with zero domain assumptions.

### 3. Parameter precedence (deterministic and inspectable)
`recipe/template defaults` → `project.yaml / metaprompts/` → `shot.yaml` → `state override`.
`cooker check <shot>` (`preflight`) resolves and prints the exact recipe, staged image
slots, parameters, and assembled prompt before spending any GPU time.

## Consequences

- Positive: Shot iteration happens through declarative YAML parameters, metaprompts, and
  versioned recipes instead of editing `media_cooker` Python code.
- Positive: Multiple projects can define radically different visual pipelines and prompt
  grammars on the exact same frozen `media_cooker` harness.
- Positive: Intermediate/Stage-2 NaN black frames are deterministically caught and retried
  or voided before compositing.
- Trade-off: Projects author lightweight YAML metaprompt files once during setup.
