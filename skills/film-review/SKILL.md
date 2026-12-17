# Film review (Checker)

Independent objective checks for Cooker film and music-video shots. **ON by default** (`cooker reviewer on|off`, director-only to toggle).

Governed by `docs/architectural-decisions/0004-fail-closed-reviewer-and-declarative-checks.md` and `docs/product-requirements/PRD-PRE-PRESENT-REVIEW-GATE.md`. Pass means **cleared the automated floor**, never approved and never a substitute for inspecting full-res outputs (see `skills/cooker-visual-qc/SKILL.md`).

## Role

- You are `agent:reviewer` (or any actor calling `review`). You never record `approved` / `rejected`.
- Every candidate starts **unverified**, not `pass`. Missing, unreachable, or errored vision **fails closed** (`may_present=false`, `action: hold`).
- Both stills (C5) and takes (C7, via their 5 extracted strip frames) go through the gate.
- **`may_present` false / `action: hold`:** do not open/present the contact sheet to the director. Run `skills/cooker-diagnose/SKILL.md` to classify the root cause (3D blocking/visual inputs vs recipe/params vs wording), apply one targeted fix, and verify on **1 seed** via `cooker stills|takes`, or ask the director. **Never PIL-/inpaint-patch candidates outside Cooker** — provenance SHA-256 checks flag tampered or untracked files.
- **`may_present` true / `action: present`:** still inspect every `show` candidate at full resolution yourself (`skills/cooker-visual-qc/SKILL.md`) before presenting to the director. `may_approve` is always false.

## Commands

```bash
cooker reviewer                                         # show on/off + active vision routing / fallback chain
cooker reviewer on|off                                  # director only (default on)
cooker reviewer --provider auto --agent-vision on --agent-model <model> \
  --api-provider openai --api-model gpt-4o --local-model gemma4:26b
                                                        # auto: steering vision agent -> API -> local Ollama -> hold
cooker reviewer --provider ollama --model qwen3.8:27b   # force a specific local model (director or agent)
cooker reviewer --provider openai --model gpt-4o        # force an API model (openai / anthropic / gemini)
cooker reviewer --reset                                 # revert runtime override back to project.yaml
cooker check <shot>                                     # pre-flight audit: Picture 1..N, recipe, prompt, traps, open flags
cooker review <shot>                                    # structural + stated objectives
cooker review <shot> --present [--quarantine]           # fail-closed present gate (provenance + heuristics + vision)
cooker review <shot> --verdict <json|@file>             # submit steering-agent vision verdict (validates + builds sheet/holds)
cooker review <shot> --hold <seed|file> --defect "..."  # compact fail-closed hold verdict (zero JSON boilerplate)
cooker review <shot> --present --provider ... --model ... # one-off model override
cooker review <shot> --present --vision off             # explicit heuristics-only override (stamps vision_bypassed)
```

## Vision routing & steering-agent handoff

- **`auto` fallback order:** (1) Steering vision-capable agent (when `agent_vision` is enabled or `COOKER_AGENT_VISION=1` and an agent is steering) → (2) configured API vision model (`openai`/`anthropic`/`gemini` when API key is present) → (3) configured local Ollama vision model → (4) **fail closed (`hold`)**.
- **Critic subagent & model tier (`skills/cooker-critic/SKILL.md`):** Prefer an independent, read-only Critic subagent running a frontier multimodal model (`prescription` is preserved on hold verdicts). Sub-frontier local Ollama VLMs (e.g. small 2B–8B quantized models) surface a warning in `cooker check` (`preflight`).
- When routed to the steering agent, `cooker stills|takes` returns **`action: inspect_required` (`may_present=false`, exit 6)** and lists exact image paths (candidate, board, `subject_compare` 1:1 strip when cast refs apply, zoomed preserve crop / 5-frame take strip). Over MCP, call `review_inspect` (and `inspect_crop` for 1:1 detail regions — never write `PIL` crop scripts) then `review_verdict`. Passing candidates require full literal observation notes + all booleans + `still_checks` answers bound to SHA-256; failed candidates can be quarantined concisely via `{file, hold: true, defects: [...]}` (CLI: `cooker review <shot> --hold <seed|file> --defect "..."`).

## What the gate checks

- **Provenance:** verifies every candidate's SHA-256 matches Cooker's run manifest (or director `cooker resume` handoff).
- **Project-declared rubrics (`<project>/metaprompts/review.yaml`):** thresholds (`board_like_mad`, `subject_proxy_mad`, `preserve_color`, `preserve_id_min_iou`, etc.), domain taste themes, and `vision_rubric_notes` are loaded declaratively from the project — never hardcoded in Cooker.
- **Taste memory & open director flags:** shot card + `decisions.log` notes/rejections; open director objections are passed directly into the vision prompt.
- **Deterministic heuristics:** latest ≤4 seeds; board MAD + tile-median MAD + layout correlation + cast `subject_mad`; grey-clay 3D stand-in survival check against C4 `grey.png`; `face_visible: false` face lock (on stills AND all 5 take strip frames); `still_preserve` color-keyed ID matte IoU, source vs locked plate, shift-registered paste match, and perimeter seam.
- **Multi-pass vision QC (fail closed):**
  1. Board & continuity checklist (orientation, `character_likeness_ok`, `costume_match_ok`, costume/props, preserve seam, **always-on photorealism**, open director flags, defects).
  2. Standalone general quality & anatomy audit on the candidate alone (hands/fingers/wrists, forearms, hips/legs/feet, faces, duplicated people, garbled props, artefacts, `fit_to_show`, `general_defects`).
  3. Per-shot literal yes/no `still_checks` (unanswered fails closed).
  4. **Any non-empty defect string blocks the candidate.**
- **C7 takes:** runs deterministic washout / near-black strip checks plus vision review across all 5 strip frames (`0%, 25%, 50%, 75%, 100%`) against `take.start`, `take.prompt`, `take.negative`, continuity, motion/camera, anatomy/quality, and defects, quarantining failed takes to `takes/_failed_gate/`.

## Never

- Call a take or still approved.
- Present a sheet when `may_present` is false, or present a candidate without completing `skills/cooker-visual-qc/SKILL.md`.
- Patch stills or video frames outside Cooker.
- Loop on prompt rewrites when the failure is in the 3D blocking or reference stack.
