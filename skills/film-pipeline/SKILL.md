# Film pipeline

Drive any film or music-video project strictly through Media Cooker (`cooker`, `media_cooker.api`, `cooker mcp`, or the Cooker Studio Chat tools). Never call ComfyUI, Blender, or ad-hoc generation/patching scripts outside Cooker.

- `status` returns every unit's checkpoint state (`C4` board, `C5` stills, `C6` prompt book, `C7` takes), `reviewer` + `reviewer_config`, and `status.next` (`shot`, `unit`, `checkpoint`, `job`, `action`, `why`).
- Before submitting `stills` or `takes`, run `cooker check <shot>` (MCP: `preflight`) to inspect the exact staged `Picture 1..N` stack, resolved route/recipe, assembled prompt, structural warnings (such as cast-reference leakage onto secondary props/figures), and open director flags.
- When the director asks to **render the next shot** (or says **next shot** / **proceed**), read `status.next`:
  1. It prioritizes finishing any shot already in progress (`C5`, `C6`, or `C7` pending) before starting the next `C4` shot in sequence.
  2. Queue `status.next.job` (`block`, `stills`, or `takes`) on `status.next.shot` via `submit`. If `status.next.checkpoint` is `C6`, call `book` first and then `submit` `takes`.
- **Architecture & project separation (ADR 0002 / ADR 0003):**
  - Media Cooker is 100% project-agnostic. Project-specific prompt recipes, templates, and custom ComfyUI workflow JSONs live inside the project folder (`<project>/metaprompts/stills.yaml`, `<project>/metaprompts/review.yaml`, `<project>/recipes/*.json`). See `skills/cooker-project-authoring/SKILL.md`.
  - Specialized still recipes and multi-stage passes (`still_recipe`, `still_subject_pass`, `still_preserve`, `take.preserve`) are **explicit opt-in only**; absent means off.
  - **Two LoRAs, two stages — do not confuse them.** Still LoRA ≠ video LoRA.
    - **Stills (Qwen):** `cast.<name>.lora` + `lora_strength` with locked cast anchor, `faceless_render` on Picture 1 when `face_visible` is true, and optional `face_detail` / `still_subject_pass`.
    - **Takes (LTX i2v):** `cast.<name>.video_lora` + `video_lora_strength` are **required** when that cast member is in an i2v shot. `takes.py` loads them and prepends `trigger`. The still LoRA is never applied to LTX.
  - **Small set dressing that drifts mid-take:** do not prompt-patch. Use `take.preserve` with a color-keyed ID matte (default `#00FF00`, configurable via `color:`), same convention as `still_preserve`.
- **Fail-closed reviewer (ON by default — ADR 0004):**
  - After every `stills` or `takes` job, Cooker runs a fail-closed present gate (provenance SHA-256, deterministic heuristics, project-declared taste themes, multi-pass vision QC, and per-shot `still_checks`). Missing/errored vision or any listed defect holds the batch (`may_present=false`, `COOKER HOLD`).
  - See `skills/film-review/SKILL.md` for routing (`auto` steering vision agent → API → local Ollama → hold) and `skills/cooker-visual-qc/SKILL.md` for the mandatory full-resolution inspection playbook.
  - **Never forward a candidate with a known defect** hoping the director will accept it.
  - **Never paste-patch or inpaint candidates outside Cooker.** Provenance SHA-256 checks flag any out-of-pipeline modification. Fix the source inputs/card and re-run through Cooker, or hand off to the director via `where` + `claim` + `resume`.
- **Root-cause diagnosis & 1-seed probe discipline:**
  - When a batch fails or is held, follow `skills/cooker-diagnose/SKILL.md` *before* touching anything: classify (1) 3D blocking geometry / visual inputs vs (2) recipe / route / parameters vs (3) prompt wording. Fix the upstream source rather than layering mask hacks or rolling more seeds.
  - After a held run, Cooker enforces a **1-seed probe** (`--seeds <N>`) before allowing a 4-seed batch, and stops after 2 consecutive holds with no director diagnosis.
- **Board integrity:** C4 approvals hash-lock the blocking previews; overwriting an approved board requires `--force` (or camera/blocking edit), archives prior renders in `blocking/_history/`, and flips C4 to `CHANGED` until re-approved.
- **Manual handoff:** when the director wants to work a frame or take by hand, give them `where <shot|filename>` (absolute paths) and `claim <shot> --note "…"`. Do not edit a claimed shot. Do not save `edit.blend` while `status.edit_sessions` is non-empty. Polish derivatives belong under `shots/<id>/polish/`, not overwriting `takes/`. After manual edits, the director runs `cooker resume <shot>` to re-sync provenance and state.
- **Approvals & progression:** when the director approves a still at `C5` and asks for a take, set `take.start` to the approved still path, call `book`, and `submit` `takes`. After `C7` is approved, run `conform` so `shots/<id>/edit/<unit>.mp4` is updated for the cut.
- **Stop rules & void handling:** at most 4 seeds a run; after 8 candidates with no pick Cooker refuses until the director's diagnosis and one change are recorded as a `note` on that checkpoint. Never route around a refusal. A black or flat result is voided to `_void/` — tell the director, ask before restarting ComfyUI, then rerun one seed with nothing else changed.
- **Architecture governance:** when changing Media Cooker engine behavior or adding a new architectural invariant, follow `skills/record-decision/SKILL.md` (update ADRs, PRDs, `docs/SYSTEM_MAP.md`, and invariant tests together).
- No paid nodes or services, and no downloads, without the director's permission for that call.
