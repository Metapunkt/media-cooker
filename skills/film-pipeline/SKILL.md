# Film pipeline

Drive the film strictly through Cooker (`pipeline/bin/cooker`, `media_cooker.api`, `cooker mcp`, or the Cooker Studio Chat tools). Never call ComfyUI, Blender, `run_shot.py`, or `finish.py` outside Cooker.

- `status` returns every unit's checkpoint state (`C4` board, `C5` stills, `C6` prompt book, `C7` takes) and `status.next` (`shot`, `unit`, `checkpoint`, `job`, `action`, `why`).
- When the director asks to **render the next shot** (or says **next shot** / **proceed**), read `status.next`:
  1. It prioritizes finishing any shot already in progress (`C5`, `C6`, or `C7` pending, such as `4.03` at `C6`) before starting the next `C4` shot in sequence (`1.02`, `1.06`, ...).
  2. Queue `status.next.job` (`block`, `stills`, or `takes`) on `status.next.shot` via `submit`. If `status.next.checkpoint` is `C6`, call `book` first and then `submit` `takes`.
- Cooker's adapters (`adapters/still.py`, `adapters/i2v.py`, `adapters/talk.py`) already encode the project's locked look:
  - **Two LoRAs, two stages — do not confuse them.** Still LoRA ≠ video LoRA.
    - **Stills (Qwen):** `cast.<name>.lora` + `lora_strength` (Lola: `lola_qie2511_v2_000001500.safetensors` @ `0.55`) with `casting/locked/lola_anchor.png`, `faceless_render` on Picture 1, and `face_detail`.
    - **Takes (LTX i2v):** `cast.<name>.video_lora` + `video_lora_strength` are **required** when that cast member is in an i2v shot. Lola: `lola_ltx25_i2v_v1_000001500.safetensors` @ `0.75`. `takes.py` loads them and prepends `trigger` (`l0la woman`). The still LoRA is never applied to LTX — without `video_lora`, expect face/hair drift (1.06 C7). If `video_lora` is missing, Cooker prints `COOKER WARN` and the prompt book says `MISSING`.
  - Faceless mannequin shots (`cast: []`, `face_visible: false`) automatically render a bare-head Picture 1 (`_bare_preview`), stage `lookdev/outfit_hero_faceless.png` (Picture 2) and its gèlè crop (Picture 3), and run the 20-step CFG 3 hero route. Do not set `still_denoise`, `still_refs`, or `still.start` on those shots.
  - Casual costume: locked cream cotton-gauze shirt and charcoal trousers; nothing on the neck or fingers. Hero costume: locked 4.03 indigo-and-gold cloth and pleated gèlè.
  - **Small set dressing that drifts mid-take** (teapot-for-calabash, etc.): do not prompt-patch. Use `take.preserve` with a `#00FF00` ID matte (`adapters/preserve.py`, same convention as `still_preserve`). Mid-roll LTX guides lock those pixels. See LESSONS.md.
- When a `stills` or `takes` job finishes, read `COOKER REVIEW` / `COOKER HOLD` / `COOKER SHOW` (or `cooker review <shot> --present`) before showing anything. Never self-approve. If `status.reviewer` is on and `may_present` is false (`action: hold`), do **not** present — apply `fix_hint` (fix card or rebuild `still_preserve.source` from the locked plate) and re-queue through Cooker within stop rules, or ask the director (ADR-025). **Do not paste-patch or inpaint candidates outside Cooker to make them presentable.** When `may_present` is true, show only `show` / pass candidates from the latest batch and wait for the director's pick.
- When the director wants to work a frame or take by hand, give them `where <shot|filename>` (absolute paths) and `claim <shot> --note "…"`. Do not edit a claimed shot. Do not save `edit.blend` while `status.edit_sessions` is non-empty. Polish derivatives belong under `shots/<id>/polish/`, not overwriting `takes/`.
- When the director approves a still at `C5` and asks for a take, set `take.start` to the approved still path, call `book`, and `submit` `takes`. If the director says proceed, go, try again, or render the next shot, that message is the approval — do not ask again.
- After `C7` is approved, run `conform` so `shots/<id>/edit/<unit>.mp4` is updated for the cut.
- Stop rules are enforced: at most 4 seeds a run; after 8 candidates with no pick Cooker refuses until the director's diagnosis and one change are recorded as a `note` on that checkpoint. Never route around a refusal.
- A result that comes back black or flat is voided to `_void/`. Tell the director, ask before restarting ComfyUI, then rerun one seed with nothing else changed.
- Fix the source still and re-take; never patch video frames. A close-up is `still_from: <wide unit>`, not an upscaled crop.
- No paid nodes or services, and no downloads, without the director's permission for that call. `LESSONS.md` has the reasons.
