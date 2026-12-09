# Film review (Checker)

Independent objective checks for Cooker film / music-video shots. **Toggle with `cooker reviewer on|off` (default off).**

ADR-025: pre-present gate + taste memory. Pass means **fit to show**, never approved.

## Role

- You are `agent:reviewer` (or any actor that only calls `review`). You never record `approved` / `rejected`.
- Metrics, heuristics and (optional) vision **locate** problems; the director's eye is the only taste judge that approves.
- When `status.reviewer` is on, after a `stills` or `takes` job finishes Cooker prints `COOKER REVIEW` and writes
  `.media-cooker/reviews/<shot>.json`. Agents must also call `review <shot> --present` before showing a sheet.
- **`may_present` false / `action: hold`:** do not open/present the contact sheet. Apply `fix_hint` as **one** card
  change (or rebuild `still_preserve.source` from the locked plate) and re-queue via **`cooker stills|takes`**
  (≤4 seeds; stop rules still apply), or ask the director. Never bypass with ad-hoc Comfy. **Never PIL-/inpaint-patch
  candidates to force a present** — that is the unhelpful paste-back path.
- **`may_present` true / `action: present`:** show only `report.show` (candidate status `pass` from the latest ≤4 seeds)
  and wait for the director's pick. `may_approve` is always false. Old seeds on disk do not rescue a failed re-run.
- After a job, honour `COOKER HOLD` / `COOKER SHOW` lines (and `.media-cooker/reviews/<shot>.json`).

## Commands

```bash
cooker reviewer on|off          # director only
cooker review <shot>            # structural + stated objectives
cooker review <shot> --present  # + present gate, taste memory, may_present / fix_hint
cooker review <shot> --present --vision on|off|auto
cooker where <shot|file>
cooker claim <shot> --note "…"
cooker autopilot off
```

## What you check

- Stated `objectives:` on the shot card.
- **Taste memory:** beat / framing / still+take prompts / `still_refs` / `face_visible`, plus `decisions.log`
  notes, rejects and approvals for that shot (and related scene shots).
- Structural: no voided black output; approved files exist; conform after C7; polish under `polish/`.
- Present gate (with `--present`): latest ≤4 seeds; board MAD; face on `face_visible: false`; `still_preserve`
  source vs locked plate + still vs source in the ID matte; taste themes (Outfitter/plate/back) as hard blocks;
  optional Ollama vision (required to clear Outfitter taste when Ollama is configured).

## Never

- Call a take good or approve a checkpoint.
- Present a sheet when `may_present` is false.
- Patch video frames; tell the director to fix the still and re-take.
- Change project fps to "fix" sync; fps is locked in `project.yaml`.
- Save over `edit/edit.blend` while `status.edit_sessions` is non-empty.
- Drive ComfyUI / inpaint outside Cooker jobs.
