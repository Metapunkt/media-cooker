# Cooker Diagnose (Root-Cause Triage Tree)

Use this skill whenever a still or take batch is held (`COOKER HOLD`), quarantined into `_failed_gate/`, or rejected by the director. Diagnose the root cause **before** touching any card, mask, or workflow — never roll more seeds or pile on prompt adjectives blindly.

## Classify Into Exactly One Primary Cause

### 1. Upstream 3D Blocking / Visual Input Problem *(Fix Here First!)*
Symptoms:
- Subject silhouette, shoulders, sleeves, arms, or posture stay boxy or awkwardly cropped because the 3D proxy itself has the wrong proportions, loose sleeves, or wrong pose.
- Camera framing cuts awkwardly through wrists, hands, or hips, forcing the image model to hallucinate anatomy at the frame edge.
- Cast reference photo bleeds onto a secondary human-shaped prop/mannequin because no prop reference or clean isolation exists.
- Lighting or geometry mismatch between the 3D board and the intended room look.

**Fix:**
- Update the 3D blocking geometry/rig/pose/lighting/camera in Blender and re-render C4 blocking (requires C4 re-approval), **OR** fix the reference image stack (`cast.<name>.references`, `still_refs`, clean stage-1 plate).
- **Do NOT** try to hide bad 3D blocking behind prompt rewrites, shrinking mask boxes, or post-hoc pixel hacks.

### 2. Recipe / Route / Parameter Problem
Symptoms:
- Image stays too close to the 3D render (`board_mad` / `subject_mad` low, plastic CG surfaces) → `still_denoise` too low or Lightning collapsing fine form.
- Inpaint seam, halo, or anatomically torn limbs/hands inside a two-stage `still_subject_pass` → mask too tight/aggressive, wrong `blank_mode`, `cfg` causing fp8 NaN voids, or two-stage crop cutting across elbows/hands.
- Reference-image count exceeded (`>3` for Qwen) or wrong workflow recipe selected.

**Fix:**
- Change **one** recipe or parameter variable (e.g., switch to clean 1-stage edit after fixing the 3D proxy, adjust `denoise`/`cfg`/`steps`/`lightning`, widen `crop`, or select a clean recipe in `<project>/metaprompts/stills.yaml` / `<project>/recipes/*.json`).
- Verify on **1 seed** (`--seeds <N>`) before running a 4-seed batch.

### 3. Prompt Wording Problem *(Last Resort Only)*
Symptoms:
- Blocking, references, and recipe parameters are verified sound, yet a specific prop detail, orientation constraint, or garment note was ambiguous or contradictory (e.g., dangling `Picture 3` reference, front-facing words on a `face_visible: false` shot).

**Fix:**
- Tighten the shot card's `still.<state>` or project metaprompt template cleanly. Run `cooker check <shot>` to verify the assembled prompt and staged slots, then probe **1 seed**.

## Stop Rules

- **One change at a time + 1-seed probe** after every held run.
- **2-hold stop rule:** after 2 consecutive holds on the same shot, STOP generating and ask the director whether to fix the 3D blocking, adjust the creative brief/reference, or take manual control (`cooker claim`).
- **Never mutate `media_cooker` engine code to work around a single shot's bad blocking or prompt.**
