# Cooker Diagnose (Root-Cause Triage Tree)

Use this skill whenever a still or take batch is held (`COOKER HOLD`), quarantined into `_failed_gate/`, voided, or rejected by the director. Diagnose the root cause **before** rolling another seed — and handle routine technical steering **autonomously** via `shot_set` without interrupting the director for sampler-knob approvals.

## Autonomous Technical Steering vs Director Proposals (`ADR 0009`)

- **Tune autonomously via `shot_set` (no director approval needed on an already-approved task):**
  - `still.<state>`, `still_refs`, `still_refine_from`, `still_recipe`, `still_cast_ref`
  - `still_lightning`, `still_steps`, `still_cfg`, `still_denoise`, `still_lora_strength` (these also cleanly override a `still_recipe`'s default sampler knobs per shot)
- **Reserve `propose(...)` for genuine Ring-1/structural baseline changes only:**
  - New or edited reusable project recipes (`metaprompts/stills.yaml`), new workflow JSONs (`still_workflow`), structural stage changes (`still_subject_pass`, `still_style`, `still_size`), or new harness primitives.
  - Never stop to ask the director for a proposal click just to change `cfg`, `steps`, `lightning`, `denoise`, `lora_strength`, or `still_refs` while executing a directive they already gave you.

## Classify Into One Primary Cause

### 1. Bare-fp8 NaN Black/Flat Void *(Infrastructure / Sampler)*
Symptoms:
- Candidate comes back black/flat (`_void/`), especially when `still_lightning: false` AND `use_cast_loras: false` (bare `fp8mixed` UNet with no bf16 LoRA attached).

**Action (autonomous):**
- Cooker automatically frees VRAM and falls back to 4-step bf16 Lightning (`still_lightning: true, still_steps: 4, still_cfg: 1.0`) on retry, and voids do **not** increment `hold_streak`.
- If a shot repeatedly voids under non-Lightning fp8, set `still_lightning: true` via `shot_set` immediately (runs in ~20s and avoids fp8 NaN).

### 2. Upstream 3D Blocking / Visual Input Stack / Reference Contradiction *(Check First for Visual Defects)*
Symptoms:
- **Reference contradiction on surgical edits:** You asked Qwen-Image-Edit to change a detail (e.g. remove a collar), but Picture 2 (`cast_ref`) or a cast LoRA *shows the old detail*, so the edit model copies the old detail straight back.
- **Multi-element unmasked `denoise=1.0` trap:** Combining a cast reference photo (`Picture 2`), a secondary human-shaped prop/mannequin, and a cross-angle `still_refs` room photo bleeds identity onto the prop or shifts camera framing (`layout_corr` drop).
- Subject silhouette, shoulders, sleeves, hands, or posture stay boxy because the 3D proxy or camera framing (`camera`, `blocking`) is wrong.
- Board exposure/lighting mismatches `still_refs` (flagged by `preflight` `exposure_check`).

**Action:**
- For reference contradiction: point `still_refs` at a reference showing the **target** detail, disable conflicting `still_cast_ref: false` / `still_lora_strength: 0` (or pick a `still_refs`-based recipe), and probe 1 seed.
- For blocking/framing issues: adjust `camera` / `blocking` via `shot_set` and re-run `block` (requires C4 re-approval).

### 3. Sampler / Recipe Tuning *(Autonomous)*
Symptoms:
- Edit didn't move / copied Picture 1 nearly verbatim, OR overshot / hallucinated.

**Action (autonomous via `shot_set`):**
- Adjust `still_lightning` (`true` for fast 4-step `cfg=1.0`, `false` for 20-step `cfg=2.5–3.0` when LoRA is attached), `still_cfg`, `still_steps`, `still_denoise`, or `still_recipe`, verify with `preflight`, and probe **1 seed**.

### 4. Prompt Wording / Prop-Enumeration Drift
Symptoms:
- Enumerating unchanged background/room/arch/prop objects inside an image-edit prompt causes Qwen-Image-Edit to *re-generate* and corrupt those objects.
- `preflight` flags prompt bloat (`prompt_words > 320`), duplicated cast/costume canon, dangling `Picture N` references, or front-facing words on a `face_visible: false` shot.

**Action (autonomous via `shot_set`):**
- On surgical edits, describe **ONLY** the region being changed + `"Leave everything else in Picture 1 completely unchanged."` Never enumerate unchanged props.

## Stop Rules

- **One change at a time + 1-seed probe** after every held run.
- **5-hold stop rule (`HOLD_STREAK_LIMIT = 5`):** after 5 consecutive creative holds on the same shot (excluding transient voids), STOP probing, run `skills/cooker-retrospective/SKILL.md`, and surface a one-click `approval_url` (`propose` or `request_approval`) to the director.

## Recovery Escalation Ladder (Prevent Churn — ADR 0010)

Always follow this order instead of jumping straight into custom recipes or patch chains:

1. **Default `_authored` route + approved canon `still_ref` (`Picture 3`) + concise shot-only `still.start`:**
   - Check `preflight.suggested_still_refs` for an already-approved C5 still sharing the same cast & costume. Anchoring `Picture 3` to an approved live-action frame solves costume/lighting continuity in 1 seed without micromanaging features in a 250+ word prompt.
   - Let the cast LoRA + `cast_ref` + `still_ref` do their job; keep `still.start` short and shot-specific.
2. **Fix 3D Blocking Proxy Fidelity at `C4` (silhouette & feature accuracy):**
   - 3D proxies do not need to be photoreal, **but the closer their geometry is to canon features, the faster downstream `C5` stills converge**.
   - Before approving `C4` (or after a silhouette/garment/hair defect), check the 3D proxy for: hairline contour (no projecting forehead shelf/visor), garment neckline/collar/placket/pocket placement, relaxed cloth drape (no shrinkwrapped bust/limbs), facing angle, and prop proportions.
3. **Custom `still_recipe` strictly as a last resort:**
   - Only when `_authored` + approved `still_ref` + accurate `C4` proxy cannot express the shot topology. Never patch-chain an old failed frame.
