# Cooker Project Authoring (Metaprompts, Recipes & Rubrics)

Use this skill when configuring a film or music-video project's custom still recipes, prompt templates, workflow JSONs, or review rubrics. Everything project-specific lives **inside `<project>/`** — never edit `media_cooker/` for project-specific aesthetics, cast prose, prop keywords, or masks (ADR 0002, ADR 0003, ADR 0004).

## Project Extension Points

### 1. `<project>/metaprompts/stills.yaml` — Prompt Templates & Opt-In Still Recipes
Declare reusable project-owned templates and specialized still routes:

```yaml
# Optional project-wide prompt defaults for authored/two-stage stills
default_back_canon: "The person in Picture 1 is a 3D stand-in seen from behind..."
default_stage1_plate_prompt: "Picture 1 is a 3D previsualisation render of the empty set..."

# Optional named templates for authored stills (opt in via `still_template: <name>` on shot.yaml)
templates:
  default: "{triggers} {picture1} {canon} {still} {style}"

# Optional specialized still recipes (opt in via `still_recipe: <name>` on shot.yaml,
# or via a project-owned declarative `when:` matcher; absent means off!)
recipes:
  hero_prop_still:
    when:
      cast_empty: true
      face_visible: false
      not_unit_flag: still_keep
    workflow: qwen_edit_v1        # built-in or <project>/recipes/<name>.json
    blocking_pass: bare           # optional Blender blocking pass for Picture 1
    denoise: 1.0
    steps: 20
    cfg: 3.0
    lightning: false
    max_images: 3
    require_any_field: [framing, picture]
    locked_fields: [still_denoise, still_refs, still]
    images:
      - role: blocking
        pass: bare
      - role: hero_asset
        path: lookdev/hero_asset.png
      - role: detail_crop
        path: lookdev/hero_asset.png
        crop: [0.34, 0.0, 0.66, 0.22]   # normalized [x0, y0, x1, y1]
        tmp_name: hero_detail_crop.png
    prompt_template: "Picture 1 is the room... {framing} Copy Picture 2 and Picture 3..."
```

Supported `when:` keys: `cast_empty`, `face_visible`, `not_unit_flag`, `unit_flag`, `state`, `route`, `shot`.
A shot card can always opt out with `still_recipe: authored` (or `still_recipe: false`) or force any recipe with `still_recipe: <name>`.

### 2. `<project>/recipes/<name>.json` — Frozen Versioned ComfyUI Workflows
Override a built-in recipe or add a custom ComfyUI API graph without touching Python:
- Built-in recipes live in `media_cooker/recipes/` (`qwen_edit_v1.json`, `qwen_masked_inpaint_v1.json`).
- Custom project recipes use `"graph_template": { ... }` with `{{image1}}`, `{{image2}}`, `{{mask}}`, `{{prompt}}`, `{{seed}}`, `{{width}}`, `{{height}}`, `{{prefix}}`, and any custom default parameter keys.
- Treat published recipes as **immutable**: bump the version (`my_workflow_v2.json`) rather than mutating a proven v1 recipe in place.

### 3. `<project>/metaprompts/review.yaml` — Declarative Review Rubrics & Thresholds
Declare project-specific review thresholds, preserve matte color, taste themes, and vision rubric notes:

```yaml
thresholds:
  preserve_color: "#00FF00"     # override per project or per shot (`still_preserve.<state>.color`)
  preserve_color_tol: 48
  board_like_mad: 10.0
  subject_proxy_mad: 14.0

default_plate_canon: set/plates/hero_plate.png

themes:
  my_hero_prop:
    keywords: [hero prop, special arch]
    objective: "Verify canon hero prop geometry"
    require_still_refs_or_prompt_groups:
      - [hero prop]
      - [single, exact count]
    advisory_note: "still_refs omitted; relying on board + explicit prompt rules"
    fail_note: "add still_refs or explicit prop rules in still.start before presenting"
    fix_hint: "bind still_refs to approved hero prop reference; verify on 1 seed"

vision_rubric_notes:
  - "Domain-specific canon rule passed into both automated vision QC and agent inspection packets."
```

## Verify Before Generating

Always run `cooker check <shot>` after editing `metaprompts/` or `shot.yaml` to verify the resolved recipe, staged images, crops, preserve color, and assembled prompt before queuing GPU work.
