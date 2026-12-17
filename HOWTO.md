# Media Cooker — Director's How-To Guide

Media Cooker (`cooker` CLI and the **Media Cooker Studio** sidebar tab in Blender) is the single source of truth for producing gated generative media projects. Every shot moves through a strict sequence of **director checkpoints (gates)** so no stage runs on unapproved inputs.

---

## 1. What Are the Checkpoints (`C1`–`C8`)?

C1 through C8 are Media Cooker's director checkpoints (gates). Each checkpoint is an approval gate where the director signs off on one stage before Media Cooker allows the next stage to run.

### Film-Wide Checkpoints (Approved Once)
- **`C1` — Checkpoint for the Brief:** The project brief (story ask, visual look, taboos, target length, GPU/time budget).
- **`C2` — Checkpoint for Script and Voice:** The locked dialogue script, voice recordings/TTS, and timing map.
- **`C3` — Checkpoint for Cast:** Character identity lock (anchor face, reference sheets, still LoRA for Qwen stills, and video LoRA via `cast.<name>.video_lora` for LTX i2v takes — both are required for cast shots; they are not interchangeable).

### Per-Shot Checkpoints (Run in Order `C4 → C5 → C6 → C7` for Each Shot)
- **`C4` — Checkpoint for Board:** The shot card (`shots/<id>/shot.yaml`: camera lens, position, framing) and Blender 3D blocking render (`blocking/<id>_start_preview.png`).
  - *Approving `C4` unlocks **`C5` Stills**.*
- **`C5` — Checkpoint for Stills:** Photorealistic AI start/end frame candidates (`stills/<id>_start_s1.png`…`s4.png` and `<id>_stills.png` contact sheet) generated from the `C4` blocking preview.
  - *Approving a still at `C5` locks its SHA-256 hash so **`C6` Prompt Book** can use that exact image.*
- **`C6` — Checkpoint for Go / Prompt Book:** The motion plan (`shots/<id>/prompt_book.md`: approved `C5` start frame, frame count, motion prompt, negative prompt, seeds, and estimated GPU time).
  - *Approving `C6` ("Go") unlocks **`C7` Takes**.*
- **`C7` — Checkpoint for Takes:** Generated video clips (`takes/<id>_s1.mp4`…`s4.mp4` and `<id>_takes.png` strip sheet). Cast i2v takes load `video_lora` from `project.yaml`. Small set dressing that morphs mid-take is locked with `take.preserve` (ID matte → mid-roll LTX guides), not prompt churn.
  - *Approving a take at `C7` unlocks **Conform**, which copies the winning `.mp4` into `shots/<id>/edit/<id>.mp4` for the Blender Sequencer timeline.*

### Final Film Checkpoint
- **`C8` — Checkpoint for Cut:** Final approval of the assembled film cut in the Blender Sequencer after every shot has passed `C7`.

---

## 2. Working in the Blender Studio Add-on (`3D Viewport` / `Video Sequencer` → `N` Sidebar → `Cooker`)

### A. The `Shot` Panel
1. **Live Activity Box:** Shows real-time status for **Ollama** (`idle` / `in memory` / `replying`) and **ComfyUI** (`idle` / `rendering stills|takes`).
2. **Checklist & Filter:**
   - Displays `Checklist: X/45 approved, Y outstanding`.
   - Use **Filter** (`All shots`, `Outstanding only`, `Scene 1`–`Scene 4`) to narrow the **Shot** dropdown.
   - Each shot in the dropdown shows its live badge (`[C7 ok]`, `[C5 ok -> C6]`, `[needs C4]`).
3. **Checkpoint Badges (`C1`–`C3` and `C4`–`C7`):**
   - Hover over any `C1`–`C7` badge in the Shot panel to read its full checkpoint tooltip and current state.
4. **Your Decision Box:**
   - Type your note in **Note** (recorded verbatim in `production/decisions.log`).
   - For **`C4` Board**, **`C6` Go (Prompt Book)**, or **`C8` Cut**, pick the checkpoint in the dropdown and click **Approve** or **Reject**.

### B. Stage-by-Stage Panel Workflow for a Shot
1. **Stage 1 — `Board` Panel (`C4`):**
   - Click **Look** to place and look through the shot's camera in the 3D Viewport.
   - If you adjust the camera in Blender, click **Save camera** to write the new position/lens into `shot.yaml`.
   - Click **Render board** to render `grey` and `preview` frames, then approve **`C4`** in the Shot panel.
2. **Stage 2 — `Stills` Panel (`C5`):**
   - Set **Seeds** (default `1,2,3,4`) and click **Generate**.
   - Click **Contact sheet** (or the magnifying glass on any thumbnail) to inspect candidates in Blender's Image Editor.
   - Click a candidate's button (e.g. `1` or `s2`) to select it, write a note in the Shot panel, and click **Approve selected** (or **Reject** to move selected bad stills into `_hold/`).
3. **Stage 3 — `Prompt` Panel (`C6`):**
   - Click **Edit prompt** to edit `take.prompt` in Blender's Text Editor, then click **Save to Shot**.
   - Click **Write Prompt Book** (`cooker.book`) to generate `prompt_book.md` with GPU time estimates, then approve **`C6`** in the Shot panel.
4. **Stage 4 — `Takes` Panel (`C7`):**
   - Click **Run takes** to generate video clips in ComfyUI.
   - Click **Review in Sequencer** to lay all candidate takes onto review channels in the Video Sequencer, or click the play button next to any take.
   - Select the winning take, write your note in the Shot panel, click **Approve selected**, and click **Conform** to drop it into `shots/<id>/edit/<id>.mp4`.
   - In a music video, the **Beat effects** box adds **Glow** and **Warp** to each unit (see section 5). Glow's result appears in the list as a new `_glow` take; approve it like any other take to use it.
5. **`Dataset` Panel (`D1`):** a character LoRA dataset (see section 6). Pick the dataset and batch, click **Sheet** to open the contact sheet, click images to select them, write your note, then **Approve** or **Reject** (rejected images move to `rejected/`). **Check** lists caption warnings and coverage gaps; **Export** copies the approved set to the folder you choose. With no dataset yet, the panel shows a form for the name, cast member and trigger.

---

## 3. Driving Cooker via the `Chat` Panel (or an External Agent)

You can also drive the entire pipeline in plain English from the **Chat** panel in Blender:

- **"render the next shot"** / **"next shot"**:
  - Automatically finds `status.next` (finishing any in-progress shot at `C5`/`C6`/`C7` before starting the next `C4` shot in sequence), writes the prompt book or approves `C4` if the preview is on disk, unloads Ollama from VRAM, and queues the ComfyUI job.
- **"s3 approved. proceed with next shot"** / **"approve s2"**:
  - Records your verbatim approval at `C5` (for stills) or `C7` (for takes) in `decisions.log`, runs `conform` (at `C7`) or sets `take.start` (at `C5`), and advances to the next unfinished shot.
- **Scene edits from chat:**
  - You can ask the chat to list scene objects/materials (`scene`), move/rotate/scale an object (`move_object`), hide/show an object (`hide_object`), or adjust a material (`set_material`, `assign_material`).
- **Shared gates with MCP / CLI:**
  - Studio Chat's LLM shares the exact same `media_cooker.api` gates (`preflight`, `propose`, Ring-2 `shot_set` locks) and `.media-cooker/events.jsonl` log as IDE MCP agents.

### Driving from an IDE via MCP (Standalone Workspace)
Open **only your film repository** in Cursor / Claude Code (leave `media_cooker` outside the workspace) and connect via MCP (`cooker mcp`). Agents receive procedural skills via `skill_list` / `skill_get`, inspect full-res frames and 1:1 crops via `view` / `inspect_crop`, run `preflight`, quarantine bad seeds via compact `review_verdict`, and log baseline improvement proposals via `propose`.

---

## 4. Command-Line Reference (`bin/cooker`)

Run from `<project>/` (or `<repo>/` containing `production/project.yaml`), or pass `--project /path/to/project`:

```bash
# 1. Inspect overall checklist, open proposals, and next action
cooker status
# status shows autopilot, auto_reroll (default on, max 2), reviewer (default on) + vision model, open_proposals, retrospective_required, and edit sessions

# 2. Inspect a shot card or its generated media
cooker shot get 1.02
cooker media 1.02
# media also lists lineage: takes/ → polish/ → edit/

# 2b. Take the reins by hand (Blender / ComfyUI / files)
cooker claim 1.02 --note "fixing still in Krita"
cooker where 1.02
cooker where 1.02_s1.mp4
cooker release 1.02

# 2c. Independent fail-closed checker (default on; never approves)
cooker reviewer                                                  # show status + active vision routing
cooker reviewer --provider auto --agent-vision on                # steering vision agent -> API -> local Ollama
cooker reviewer --provider ollama --model qwen3.8:27b            # or openai / anthropic / gemini
cooker check 2.01                                                # pre-flight audit (sampler, prompt_words, exposure, traps)
cooker review 2.01 --present [--quarantine]                      # fail-closed present gate
cooker review 2.01 --hold s105 --defect "camera angle drifted"   # compact fail-closed hold without a JSON file
cooker review 2.01 --verdict @verdict.json                       # submit full steering-agent pass/fail verdict
cooker reviewer off                                              # director-only opt-out
cooker auto-reroll [on|off]                                      # toggle autonomous re-rolls (max 2 before escalating)

# 2d. Proposal inbox & built-in skills (ADR 0006)
cooker skills                                                    # list built-in procedural skills
cooker skills cooker-retrospective                               # print a skill
cooker propose recipe "Add two-stage cast-in-room recipe" --target metaprompts/stills.yaml --shot 2.01
cooker proposals --status open
cooker --as director proposals --resolve prop-1234abcd --to accepted --note "Approved for C1 update"

# 2e. Pack a cast voice kit for later projects
cooker voice pack ada

# 3. Render C4 blocking, C5 stills, C6 prompt book, and C7 takes
../pipeline/bin/cooker block 1.02
../pipeline/bin/cooker --as director approve C4 shot:1.02 --note "camera ok" --file shots/1.02/shot.yaml --file shots/1.02/blocking/1.02_start_preview.png

../pipeline/bin/cooker stills 1.02 --seeds 1,2,3,4
../pipeline/bin/cooker --as director approve C5 shot:1.02 --note "s1 approved" --file shots/1.02/stills/1.02_start_s1.png

../pipeline/bin/cooker book 1.02
../pipeline/bin/cooker --as director approve C6 shot:1.02 --note "go" --file shots/1.02/prompt_book.md --file shots/1.02/shot.yaml

../pipeline/bin/cooker takes 1.02
../pipeline/bin/cooker --as director approve C7 shot:1.02 --note "s1 approved" --file shots/1.02/takes/1.02_s1.mp4

# 4. Conform the approved C7 take into shots/<id>/edit/<id>.mp4
cooker conform 1.02

# 5. Finishing & delivery (C8): instrumental score, VSE cut with cards, and mastered MP4
cooker score --tags "warm cello, sparse piano, winter" --duration 34 --seeds 1,2,3
cooker cut --audio music/score_s1.wav --render --excerpt 30      # builds edit/edit.blend (Standard transform + cut: cards) & renders excerpt
cooker cut --audio music/score_s1.wav --render                   # full cut render -> edit/edit_cut.mp4
cooker deliver --grain 6 --upscale 2 --target-lufs -16           # H.264/AAC master + EBU R128 loudness verification
```

Declarative title cards, intertitles, end cards, and default score audio can be placed under `cut:` in `project.yaml` or in `edit/cut.yaml` (`title`, `intertitles: [{before: "2.01", text: "...", seconds: 2.5}]`, `end_card`, `audio`). For independent visual QC in multi-agent setups, see `skills/cooker-critic/SKILL.md` (sub-frontier local Ollama VLMs trigger a warning in `cooker check`).

---

## 5. Making a Song (`kind: song` or `music_video`)

In Blender, the **Song** panel (sidebar, Cooker tab) does all of this with buttons. Select scores and takes by
clicking them, write your note, then decide. In a music video, **Put Song in This Edit** lays the final take on
channel 5 with a marker at each section, so the picture can be cut to it.

```bash
cooker new ~/Music/my_song --kind song      # project.yaml, songs/, decisions.log
cooker new ~/Films/my_film --kind film      # film/video project (`--kind video` is an alias)
cd ~/Music/my_song
cooker song doctor                           # read-only: ComfyUI, YuE2 nodes and checkpoint, DAWs
cooker song new demo --title "Demo"          # then write songs/demo/song.yaml and lyrics.txt
cooker song check demo                       # advice on the style tags and lyrics

cooker approve M1 song:demo --note "<your words>" --file songs/demo/song.yaml --file songs/demo/lyrics.txt
cooker song plan demo                        # four scores, no audio
cooker approve M2 song:demo/r01 --note "go" --file songs/demo/rounds/r01/round.yaml \
       --file songs/demo/rounds/r01/scores/score_0.abc --file songs/demo/rounds/r01/scores/score_3.abc
cooker song render demo --take A --score songs/demo/rounds/r01/scores/score_0.abc     # up to four takes

cooker approve M3 song:demo/r01 --note "<what you heard>" --file songs/demo/rounds/r01/take_A.flac   # close
cooker approve M3 song:demo/r01 --verdict rejected --note "<what you heard>" --file .../take_B.flac  # not close

cooker song round demo --change "retake A's lost words in bars 43-46"
cooker song stems demo --file songs/demo/rounds/r01/take_A.flac
cooker approve M2 song:demo/r02 --note "go" --file songs/demo/rounds/r02/round.yaml --file songs/demo/rounds/r01/take_A.flac
cooker song retake demo --take A2 --source songs/demo/rounds/r01/take_A.flac --bars 43-46

cooker approve M4 song:demo --note "A2 is the one" --file songs/demo/rounds/r02/take_A2.flac
cooker song archive demo                     # final/: take, stems, score, lineage, verdicts, YuE2 .song
cooker song barmap demo                      # barmap.json for cutting picture
cooker song session demo --daw blender --render   # or --daw lmms
```

`cooker status` always names the next step. The session holds the stems of the one picked take; edit levels in Blender
or LMMS, then `--render` again for a new mix version.

**Picture to the song** (a `music_video`): put `song_at: 46.3` on a shot card, the second of the song where its take
starts. In Blender, the Takes panel's **Beat effects** box does both: choose the glow region, or the reference video
and its start second, then click **Glow** or **Warp** on the unit.

```bash
cooker fx glow 2.04 --region chest           # beat pulse on the approved take; approve the _glow file at C7
cooker fx warp 2.04 --ref refs/dance.mp4 --start 6.0   # reference movement retimed to the beat
```

## 6. A Character Dataset (for a LoRA)

In Blender, the **Dataset** panel does all of this with buttons (see section 2B).

```bash
cooker dataset new atanda --cast atanda --trigger ATNDA   # then edit datasets/atanda/dataset.yaml
cooker dataset batch atanda                  # datasets/atanda/batches/b01/: put NN_slug.png + NN_slug.txt there
cooker dataset sheet atanda --batch b01      # contact/b01.jpg to screen
cooker approve D1 dataset:atanda/b01 --note "<your words>" --file datasets/atanda/batches/b01/01_closeup.png
cooker approve D1 dataset:atanda/b01 --verdict rejected --note "<why>" --file .../03_street.png   # to rejected/
cooker dataset check atanda                  # caption advice, coverage counts and gaps
cooker dataset export atanda --out ~/train/atanda   # images, captions, control pairs, manifest
```

---

## 7. Project Metaprompts, Deterministic Baseline & Governance Docs

Media Cooker itself is 100% project-agnostic (`docs/SYSTEM_MAP.md`, `docs/architectural-decisions/0001`–`0011`). Project-specific customization lives strictly inside your project folder and is SHA-256 locked under **`C1`** (`decisions.baseline`):
- `<project>/project.yaml` — cast, LoRAs, fps, working size, `comfy.timeout`, optional `models:` overrides (`.gguf` auto-selects `UnetLoaderGGUF` / `CLIPLoaderGGUF`), and look defaults.
- `<project>/metaprompts/stills.yaml` — opt-in still recipes, custom reference crops, and prompt templates.
- `<project>/metaprompts/review.yaml` — custom review thresholds, preserve matte hex color (`preserve_color`), domain taste themes, and `vision_rubric_notes`.
- `<project>/recipes/<name>.json` — versioned ComfyUI workflow overrides or custom `graph_template` JSONs.
- `<project>/.media-cooker/proposals.jsonl` — agent-submitted proposals (`cooker propose` / `cooker proposals`) reviewed by the director before any baseline update is executed.

See `skills/cooker-project-authoring/SKILL.md` for authoring examples, `skills/cooker-retrospective/SKILL.md` for the anti-scripting & underperforming-skill protocol, and `skills/record-decision/SKILL.md` when updating Media Cooker's ADRs and PRDs.

