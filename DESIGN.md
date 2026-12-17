# Media Cooker — The Generative Media Kit: design

Status: accepted 2026-10-17 (ADR-023, ADR-024). Built so far: stages 1 to 4 of section 12 (3.07 proof). Command:
`pipeline/bin/cooker`.

A reusable, local-first pipeline for making narrative AI films with Blender and ComfyUI, from brief to delivered master,
driven by an agent (Cursor now, a local LLM later) with a human director deciding at fixed checkpoints. Seam Allowance
is its first project.

## 1. What it is

Three layers:

| Layer | What it holds | Where |
| --- | --- | --- |
| The tool repo | a Python package and CLI (`cooker`): stages, gates, ComfyUI and Blender adapters, checks, edit conform | `pipeline/` |
| Skills | the procedural knowledge for the agent: how to run each stage, the rules, the prompt templates | `pipeline/skills/`, linked into Cursor |
| Project folders | one per film, made from a template: brief, decisions, cast, set, shots, audio, edit, delivery | `production/` for Seam Allowance; `projects/<name>/` for later films |

The rules that matter live in code and data, not in the agent's memory. A command cannot run until the checkpoint before
it is recorded as approved. That keeps a weaker local model from going off the rails, and stops a strong one from
skipping steps the way this production did.

## 2. Principles

Each principle comes from a failure, either in this production or in the sources reviewed (Claudia wiki, Higgsfield
breakdowns, LTX 2.5 mode tests).

1. **The director decides at checkpoints, and only there.** At each checkpoint: one artefact, one question, a default.
   The answer is logged verbatim and dated. Silence never approves generation.
2. **Fix the source, never the frame.** A fault goes back to the still, the prompt or the blocking, and everything built
   on it is re-made. No masks, paste-backs, face patches or repainting of generated frames.
3. **Blender is the instruction, not the image.** Blender owns the set, the camera, the blocking and the timing. Grey
   playblasts and passes condition the video model. Approved photographic stills and character references own the look.
   Blender renders are not composited into the final picture unless a shot is explicitly designed as 3D.
4. **The first frame carries identity; everything outside it is invented.** Anything that must appear later in a shot
   (a portrait, a prop, a second person) is either in the first frame, given as a reference, or shot as its own insert.
5. **Coverage over heroics.** Subtle acting and multi-beat actions are weak in generated video. Shots are planned as
   coverage (a held reaction, an insert, a reverse) and cut in the edit, not demanded as one continuous move.
6. **Takes are judged against the board and the story, by eye.** Metrics (face similarity, head count, flash) can reject
   a take; they never approve one.
7. **The film renders end to end at every stage.** Animatic, then stills, then takes, replacing each other in the same
   edit. Every checkpoint is reviewed in context.
8. **Prompts are written like a script and read before generation.** Blocking at 0 s, timestamped beats, one camera move,
   the end state named, locks stated. Prompts are filled from templates and shot data.
9. **A complaint stops all generation.** Every queued and running job, not only the one named.
10. **Local only.** ComfyUI and Blender on this machine. No Magnific, no cloud generators, unless a project brief
    explicitly says otherwise.

## 3. Roles

- **Director (person):** taste, story, approvals at checkpoints. Edits the cut in the Blender video sequence editor (VSE) whenever they like.
- **Driver (agent):** runs the stages, writes shot data and prompts, queues generation, assembles the edit, reports.
  Asks the director only at checkpoints, on a failure that needs a person, or for a taste call.
- **Checker (separate agent or fresh context, optional):** reviews takes and cuts against the board, frame by frame, and
  reports each note as done or not, with evidence. It never reviews its own work. A review that returns nothing is a failure.

## 4. Stages and checkpoints

| # | Stage | Output | Checkpoint |
| --- | --- | --- | --- |
| 1 | Brief | the ask verbatim, look, taboos, length, budget (time and GPU), finish targets | **C1 Brief** |
| 2 | Script and sound | script, dialogue recorded or TTS, timing map | **C2 Script and voice** |
| 3 | Cast | character canon text, reference sheets, identity LoRA if needed, four test stills | **C3 Cast** (per character) |
| 4 | Set | Blender set, proxies, lighting intent | (shown with the board) |
| 5 | Board and animatic | shot cards; Blender cameras per shot; grey blocking; animatic in the VSE with sound | **C4 Board** |
| 6 | Start frames | per shot: first frame (and end frame if used), inserts, references | **C5 Stills** (one batch per scene) |
| 7 | Prompt book | per shot: route, filled prompt, inputs, estimated GPU time | **C6 Go** (per scene) |
| 8 | Takes | pilot (short), then full; several seeds | (driver screens; director picks) |
| 9 | Take selection | contact sheet and clips per shot, in the cut | **C7 Takes** (one batch per scene) |
| 10 | Edit | cut in the VSE; approved takes conformed and swapped in | |
| 11 | Finish | grade, sound mix, titles, checks | **C8 Cut** (excerpt first, then full) |
| 12 | Delivery | master, versions, archive | |

Rules:

- A change after approval needs approval again, stated in one line (what changed, why).
- An excerpt (20–40 s) goes to C8 before the full cut.
- Notes are logged verbatim against the shot id, and every note is applied. When two notes conflict, the later one wins.
- Within a stage the driver works without asking. Between stages, the gate decides.

## 5. The shot

Every shot is a folder with one data file. The data file is the single source of truth for what the shot is and how it
is made.

```yaml
# shots/3.07/shot.yaml
id: "3.07"
beat: "Lola's pleasure at the dress fades; she looks across the room at her grandmother's portrait."
duration: 5.0
audio: { slice: audio/timing.yaml#3.07 }
cast: [lola]
route: coverage            # see routes below
coverage:
  - id: 3.07a              # held MCU, Lola's grin fades, eyes go left out of frame
    route: i2v
    first_frame: approved/3.07a_first.png
    camera: { blender: CAM_3.07a, move: none }
  - id: 3.07b              # insert: the portrait, slow push, focus settles
    route: blocked
    first_frame: approved/3.07b_first.png
    blocking: blocking/3.07b_playblast.mp4
prompt:
  template: i2v_performance
  blocking_0s: "..."
  beats: ["0-1s ...", "1-3s ...", "3-5s ..."]
  camera: "..."
  end_state: "..."
  locks: ["exactly one woman", "..."]
status: { stills: approved, prompts: pending, takes: none }   # written only by the CLI
```

### Routes

| Route | When | Inputs |
| --- | --- | --- |
| `still` | a held moment, an insert, a 2.5D move | approved still; motion done in Blender or the edit |
| `i2v` | simple action, simple or no camera move | first frame + script prompt |
| `flf` | a known start and end state, small change between them | first and last frame + prompt describing the change |
| `blocked` | the camera move, layout, screen direction or timing matters | first frame + Blender grey playblast as control video (IC-LoRA) + prompt describing the look |
| `talk` | dialogue on camera | first frame + dialogue audio (InfiniteTalk) |
| `coverage` | the beat needs more than one angle | a list of sub-shots, each with its own route |

The board decides the route. Rule of thumb from the sources: if it is faster to animate the move than to describe it,
block it in Blender. If the beat depends on subtle acting, keep the camera simple and cover it.

### Blocking rules

- Grey geometry, the real camera, the real timing, rendered from the shot camera at project fps.
- Pull the camera back far enough for the model to read the layout; mostly-grey close frames fail.
- The proxy is called a placeholder in the prompt, and what not to copy from it is listed.
- Props retired from the story are deleted from the blocking, not just hidden in the prompt.

## 6. Capabilities and adapters

The pipeline names capabilities, not models. `project.yaml` maps each capability to a frozen ComfyUI graph.

| Capability | Current local backend | State on this machine |
| --- | --- | --- |
| `still` | Qwen-Image-Edit-2511 + character LoRA | installed, proven |
| `edit` | Qwen-Image-Edit-2511 | installed, proven |
| `i2v`, `flf` | LTX 2.3 22B distilled or Wan 2.2 TI2V/GGUF (`models.i2v`) | installed, proven |
| `score` | ACE-Step 1.5 turbo (`models.score`, ComfyUI core audio nodes) | built-in (`cooker score`; YuE2 remains for `song`/`music_video`) |
| `blocked` | LTX 2.3 + IC-LoRA Union Control (depth / canny / pose) | **IC-LoRA not installed** |
| `identity_ref` | LTX + Licon MSR LoRA | installed; **never tested under its own conditions** (clean full-body reference, short label, 50 fps, "she is alone", ref strength 1.5) |
| `talk` | Wan 2.1 InfiniteTalk 480p (ADR-013) | installed, proven |
| `tts` | F5-TTS | installed |
| `upscale` | LTX spatial upscaler; Lanczos for the rest | installed |
| `matte` | LTX Alpha Gen LoRA | not installed; only needed if a shot is composited |
| `timeline` | LTX Director (WhatDreamsCost) | installed, untested; optional |

Adapter contract (one small Python class per capability):

- `inputs`: typed fields (image paths, video paths, prompt, seed, frames, fps, size).
- `graph`: a ComfyUI API-format JSON saved in `pipeline/graphs/`, with named slots the adapter fills. Graphs are
  frozen: changing one makes a new file and a new version.
- `run`: stage inputs, queue, wait, collect, write `takes/<id>_<route>_s<seed>_v<n>.mp4` plus a sidecar
  `.json` (graph version, every input hash, seed, prompt, time taken).
- Node-pack commits and model file hashes are recorded in `pipeline/env.lock` so a take can be reproduced.

No custom ComfyUI nodes. Existing packs (LTXVideo, KJNodes, VideoHelperSuite, WhatDreamsCost) cover every capability,
and the adapters talk to ComfyUI over its HTTP API, as `production/ai/comfy.py` does today.

## 7. Gates in code (built)

- Every decision is one JSON line appended to `decisions.log`: time, checkpoint, scope (`project`, `cast:NAME`,
  `scene:N`, `shot:ID`), verdict (`approved`, `rejected`, `note`), the director's words verbatim, who recorded it, and
  the SHA-256 of every approved file. Recorded only with `cooker approve`; never edited.
- State is computed from the log, never stored. The latest approved or rejected record whose scope covers a unit wins,
  so a shot-level decision overrides an earlier scene batch.
- Stills (C5) and takes (C7) approvals cover a unit only if they list one of its files (files start with the unit
  id). If an approved file's content changes, the unit shows `CHANGED` and is blocked until approved again.
- Checkpoints cascade: C5 counts only after C4, C6 after C5, C7 after C6, and only if given after them. A re-approved
  board or new stills make the later approvals `STALE`.
- `cooker gate <unit> C6` (and every generating command, once built) refuses unless C1, C2, the unit's cast (C3) and
  every unit checkpoint up to the one named are approved.
- `cooker stop` clears the ComfyUI queue, interrupts the running job and ends background Blender renders (never an
  interactive Blender). The driver runs it on any complaint.
- Approved files are immutable (ADR-008 carries over). A replacement is a new version plus a new approval.

## 8. Edit and finish in the Blender VSE

The edit lives in `edit/edit.blend`, in the same Blender as the set. Comfy and Blender stay in sync through file
conventions, not plugins.

**Stable media paths.** Each unit (a shot, or a coverage sub-shot) has fixed edit-facing files:

```text
shots/3.07/edit/3.07a.mp4      # what the edit shows: animatic → still → approved take
shots/3.07/edit/3.07a.wav      # sync sound for talking shots
shots/3.07/polish/             # optional upscale/glow; never overwrite takes/
```

`cooker conform 3.07a` writes `edit/3.07a.mp4` from the latest approved source, normalised to project fps, size and
colour (BT.709, edit-friendly intra-frame codec), keeping the version history in `edit/versions/`. The VSE strip
points at the fixed file, so a re-render shows up in the cut on reload, with the editor's in and out points,
transitions and effects untouched. Re-edits never break when a take is replaced, and replacing a take never needs the
edit to be redone. `cooker where` lists these paths for hand edits; path-only strip retargets keep timing.

**Channel convention** (top visible channel wins, so the film always plays end to end):

| Channel | Content |
| --- | --- |
| 1 | scene strips of the Blender shot cameras (live grey animatic) |
| 2 | `shots/<id>/edit/<unit>.mp4` per unit |
| 3–4 | inserts, overlays, titles |
| 5+ | audio: dialogue, room tone, effects, music (stems kept separate) |

**Who writes `edit.blend`.** The director edits it freely. The driver changes it only through headless scripts
(`cooker edit build`, `cooker edit sync`), and only when the director is not editing: the driver checks that no Blender
process has the file open, and saves the previous version to `edit/versions/` first. The driver never overwrites a cut
the director has touched without saying so.

**Finish.**

- Grade: one LUT or colour-balance modifier per clip, chosen from sampled frames. Never per-frame.
- Sound: mix in the VSE, loudness-normalised on export (target in `project.yaml`).
- Render: `cooker render cut` runs a headless VSE render to `edit/renders/v###.mp4`, then the checks: duration against
  the board, black and flash frames, loudness, BT.709 tags, a contact sheet per scene.
- A plain-data export of the cut (`edit/cut.json`: strips, sources, in and out points) is written on every render, so
  the agent can read the edit without opening Blender. It also gives a later OpenTimelineIO export if one is ever needed.

**The Studio add-on.** Everything above runs headlessly through `cooker`. Since 3.07 the director wants to work on
taste calls inside Blender as well; section 14 (proposed) describes the add-on, section 15 how the director and agents
share the work without conflicts, and section 16 the API any agent hooks into.

## 9. The agent side

### Commands

| Command | Does |
| --- | --- |
| `cooker status [shot]` | current stage, what blocks it, the single next action |
| `cooker new <project>` | project folder from the template |
| `cooker board` | builds or updates the animatic from shot cards and Blender cameras |
| `cooker block <shot>` | renders grey and lit preview frames for every unit and blocking state from its shot.yaml camera, plus `board/<shot>_board.png`; the project's `blender.hook` (`setup(unit, state)`, `PASSES`) places camera, cast and lights |
| `cooker stills <shot>` | start-frame candidates (reframed to the board where a face shows), likeness and head turn per face, a numbered sheet (built) |
| `cooker book <shot>` | the prompt book with GPU time; refuses unless start and end frames are the files approved at C5 (built) |
| `cooker takes <shot> [--seeds]` | runs the book (after C6), plain or guided by end frames, with a contact sheet and end-frame likeness (built) |
| `cooker approve <checkpoint> <scope> --note "<verbatim>" [--file ...]` | records a director decision (built) |
| `cooker conform <shot>` | copies each unit's approved take to `shots/<id>/edit/<unit>.mp4` (built; normalising and versions to come) |
| `cooker cut [--audio ...] [--render] [--excerpt s]` | builds `edit/edit.blend` (Standard view transform, declarative `cut:` cards, score audio) and renders excerpt/full cut (built) |
| `cooker score --tags "..." [--duration s] [--seeds ...]` | generates instrumental film score WAVs under `music/` via ACE-Step 1.5 turbo (built) |
| `cooker deliver [--grain n] [--upscale f] [--target-lufs -16]` | masters rendered cut with optional Lanczos upscale, temporal grain, linear loudnorm, and EBU R128 verification (built) |
| `cooker stop` | cancels every job, ComfyUI's queue and running job, and background Blender renders (built) |
| `cooker shot get <shot>` / `shot set <unit> <key> <value> [--expect hash]` | reads a card; sets one value, comments and layout kept, compare-and-swap (built) |
| `cooker claim / release <shot>`, `cooker autopilot [on\|off]` | who drives a shot; whether agents may act (built) |
| `cooker where <shot\|file>` | absolute paths to open for manual work; lineage takes→polish→edit (built) |
| `cooker reviewer [on\|off] [--provider ...] [--model ...]`, `cooker review <shot> [--present] [--hold <seed> --defect ...]`, `cooker check <shot>` | fail-closed Checker (default on; configurable steering-agent/API/local vision + compact holds); pre-flight sampler/exposure/bloat audit; never approves (built) |
| `cooker propose <kind> "<summary>"`, `cooker proposals [--status ...] [--resolve ...]` | proposal inbox (`.media-cooker/proposals.jsonl`) for baseline/harness evolution without mid-shot drift (built) |
| `cooker skills [name]` | list or read built-in procedural skills without filesystem paths to `media_cooker` (built) |
| `cooker voice pack <cast>` | reusable voice reference kit from casting/<cast>/voice (built) |
| `cooker jobs [--all]`, `job <id> [--wait]`, `cancel <id>`, `worker` | the shared queue (built); `block`, `stills`, `takes` queue a job and follow it, `--detach` returns at once |
| `cooker events [--since n]` | everything that happened, numbered (built) |
| `cooker mcp` | standalone MCP server (`mcp 1.x` & `2.x`; global or per-project; serves `skill_list`, `skill_get`, `view`, `inspect_crop`, `preflight`, `propose`, etc.) |

Every command takes `--json` and `--as <actor>` (`director`, `director (studio)`, `agent:<name>`; default `COOKER_ACTOR`,
else `director` on a TTY or `agent:cli` non-interactively). Agents set `COOKER_ACTOR`; the MCP server defaults to `agent:mcp`.

### Skills

| Skill | Teaches |
| --- | --- |
| `film-pipeline` | the stages, checkpoints (`C1`–`C8`), peer interfaces, stop rules; start here |
| `film-review` | fail-closed review gate (`cooker review --present`), vision routing, compact holds vs strict pass verdicts, quarantine |
| `music-pipeline` | YuE2 round-based song scoring (`M1`–`M4`), stem lift, bar maps, Blender/LMMS DAW sessions |
| `cooker-visual-qc` | mandatory full-res + `inspect_crop` 1:1 forensic visual audit (silhouette, hands/wrists, hips/legs, costume, likeness, props, seams) |
| `cooker-critic` | independent, read-only, fresh-context Critic subagent contract (frontier multimodal model + structured `prescription`) |
| `cooker-diagnose` | root-cause triage tree (*3D blocking vs reference stack vs recipe vs prompt*) without mid-shot baseline drift |
| `cooker-project-authoring` | authoring `<project>/metaprompts/*.yaml` and `<project>/recipes/*.json` under the `C1` baseline digest |
| `cooker-retrospective` | two-check anti-scripting & underperforming-skill/recipe escalation (`propose` -> inform director before baseline changes) |
| `record-decision` | mandatory 5-step ADR + PRD + `SYSTEM_MAP.md` + skill + invariant-test sync checklist |

Each rule in a skill links to the failure it came from (this production's ADRs and transcripts, or the source). A skill
stays short; the long history goes in `pipeline/skills/<name>/reference.md`.

### Working with a local model

A local LLM (for example a Qwen coder model through Ollama) gets the same CLI and skills. What makes that workable:

- `cooker status` always gives the next step, so it doesn't need a long context.
- Prompts are filled from templates; the model fills fields, not free text.
- The gates are enforced by the CLI, so a skipped checkpoint is impossible rather than discouraged.
- Taste decisions stay with the director.

A stronger model does more between checkpoints. A weaker one is slower but cannot skip a gate.

## 10. Folder layout

```text
media_cooker/                  # the reusable generative media kit
  DESIGN.md
  media_cooker/                # Python package: cli, api, gates, shots, workspace, adapters/
  blender/                     # bpy scripts & Cooker Studio extension (blender/extensions/media_cooker/)
  fx/                          # beat-sync & video polish helpers
  skills/                      # the skills listed above
  brand/                       # Media Cooker brand SVGs & PNGs
  tests/                       # unit & integration tests

my_film/                       # any project driven by Media Cooker
  project.yaml
  decisions.log                # append-only; ADRs only for pipeline-wide rules
  shots/<id>/shot.yaml, stills/, blocking/, workflows/, takes/, edit/
  edit/edit.blend, versions/, renders/, cut.json
```

A new project made with `cooker new` gets the full template: `brief/ script/ cast/ set/ audio/ shots/ edit/ delivery/`.

## 11. What carries over and what changes

Carries over unchanged: the locked costume and identity decisions (ADR-001 to ADR-007), immutability (ADR-008), the
InfiniteTalk route (ADR-013), every approved lock and approved shot. The brief, script and Lola's locks are recorded in
`decisions.log` as carried-over approvals (C1, C2, C3).

Changes:

- Only new and re-opened shots use the pipeline. Nothing made before is moved or migrated.
- ADR-009 (QC gates) is restated as the checkpoint table above; still approval (C5) is a per-scene batch, enforced by
  the CLI.
- Per-shot decisions go in `decisions.log`; ADR-012 to ADR-022 stay as history.
- New shots are shot data plus shared adapters, not per-shot `run_*.py` scripts. The existing scripts stay as they are.
- Composites of photographic layers over Blender plates stop being a default route. They return only if a shot is
  deliberately designed that way and approved at C4.

## 12. Build order

1. Skeleton: CLI, `decisions.log` gates, shot loading, `cooker status`. No generation.
2. Adapters for routes already proven (`still`, `i2v`, `flf`, `talk`), wrapping today's graphs unchanged.
3. Blender side: shot cameras, playblast, `edit build`, `conform`, `render cut`, with Seam Allowance's existing approved
   material placed into the VSE.
4. Proof on one beat end to end: 3.07 as coverage, through every checkpoint, cut in context.
5. Then the missing capabilities, each with a short fair proof before use: IC-LoRA union control for `blocked`, and MSR
   under its own conditions.

## 13. Decided (2026-10-17, ADR-023)

1. Only new and re-opened shots use the pipeline.
2. `decisions.log` replaces per-shot ADRs; ADRs are for pipeline-wide rules only.
3. Stills and takes are approved per scene in batches.
4. 3.07 is the proof beat.
5. Name: GenAI Film Kit. (Renamed by ADR-024: Media Cooker — The Generative Media Kit.)
6. The edit lives in the Blender VSE. No custom ComfyUI nodes and no Blender add-on unless clearly needed later.
   (Revisited after 3.07 by ADR-024: the add-on in section 14.)

**Names (ADR-024).** `media_cooker` everywhere a name identifies the kit: the PyPI project, the import package
(`pipeline/media_cooker/`), the Blender extension id and the MCP server id. PyPI shows it at
`pypi.org/project/cooker-film-kit/` (its URLs always use the normalised form) and `pip install media_cooker` works.
The command is `cooker`; environment variables start with `COOKER_`; runtime state lives in `.media-cooker/`; ComfyUI outputs
go under the `cooker/` prefix.

## 14. Studio: the Blender add-on (accepted, ADR-024)

The director's hands-on surface for taste calls, inside the Blender that already holds the set, the cameras and the
edit. It is a thin client: it never imports the kit or runs a generation itself. It calls `cooker ... --json` and
renders what comes back, so the agent, the CLI and the add-on always see the same state.

**Where it lives.** `pipeline/blender/extensions/media_cooker/` ("Cooker Studio", extension id `media_cooker`,
Blender 5.1+). `pipeline/blender/extensions/` is added once in Blender as a local extension repository, so Blender loads
the add-on straight from the repo. A "Cooker" tab in the sidebar of the 3D View and the Sequencer, and a Save to Shot
button in the Text Editor for prompts opened from it. It finds `pipeline/bin/cooker` next to itself and the project from
the open .blend (both can be set in its preferences), acts as `director (studio)`, and refreshes whenever
`.media-cooker/events.jsonl` grows. The shot is picked in the Shot panel (following the playhead in the edit comes with
`edit build`).

Built (v0.1): Shot (states, next action and why, claim, autopilot, C4/C6/C8 decisions with a verbatim note), Board
(look through a unit's camera from its card, save the scene camera back through the hook's `camera_spec`, render
board), Stills (thumbnails numbered as on the sheet, select, view, approve or reject, generate), Prompt (edit the prompt
in the Text Editor, set any value, write the book), Takes (run, review as strips, select the active strip's take,
approve, conform), Jobs (queue, logs, cancel, stop all). Not yet: mask-and-fix on a still, Open in ComfyUI.

The project hook gains two functions for this: `place_camera(spec, cam)` and `camera_spec(cam, old)`.

**Panels.**

| Panel | What the director can do |
| --- | --- |
| Shot | see beat, route, duration and C4..C7 states (ok, pending, rejected, changed, stale, blocked); claim or release the shot |
| Board | frame with Storytools, then "Save camera to shot" (writes position, target, lens, shift, focus to `shot.yaml`); "Render board" |
| Stills | candidates as thumbnails; open one full size; approve or reject with a note in their own words; draw a mask on a still and queue a fix with a prompt |
| Prompt | edit the take prompt, negative, seeds, frames, guide frames; "Write book" |
| Takes | load every candidate as a muted strip on the review channels above the shot's slot; switch between them while playing the cut; approve the selected strip; conform; in a music video, Glow and Warp per unit |
| Song | a song's M1..M4 steps; select scores and takes, decide with a note; put the song in the edit; snap cuts to bars |
| Dataset | a character dataset's batches with each image's D1 state; contact sheet; screen selected images with a note; check; export |
| Jobs | the shared queue: what is running, what is waiting, progress, cancel one, stop all |
| Mode | autopilot on or off for the project |

Every panel is optional to use: the director can do any step by hand, leave any step to the agent, or mix them, shot by
shot and step by step.

**Open in ComfyUI.** For any still, fix or take, "Open in ComfyUI" writes the exact graph the kit would run (prompts,
seeds, guide frames filled in) into ComfyUI's workflow browser as `cooker/<unit>_<kind>.json`. The director tweaks and
runs it in ComfyUI; anything saved under the `cooker/<unit>` output prefix is imported into the shot folder as a
candidate (`<unit>_m<n>`) and appears in Blender with the agent's candidates.

**Storytools and Storypencil.** Both are free (GPL) extensions and stay unmodified. Storytools is for framing cameras and
sketching over blocking; Storypencil for the edit scene and jumping from a strip to its shot. The add-on depends on
neither: it reads what they leave in the file (cameras, markers bound to cameras, scene strips), so an update that breaks
one of them does not break the kit. The edit scene holds one set scene; each shot's scene strip overrides the camera
(`scene_camera`), so the set is never copied per shot.

**Channels** (extends section 8): 1 shot cameras, 2 approved takes, 3–4 inserts and titles, 5–9 audio, 10 and up review
channels for candidates, one take per channel (muted except the approved one; never rendered).

## 15. Director and agents working together (accepted, ADR-024)

**One state.** The truth is the files: `shot.yaml`, `decisions.log`, the media in `shots/`. Runtime coordination lives
in `production/.media-cooker/` (not versioned): `jobs/`, `claims.json`, `state.json` (autopilot, reviewer), `sessions/`,
`events.jsonl`. Neither side keeps its own copy of anything.

**One job queue.** Everything that uses the GPU or a headless Blender is a job: `cooker submit stills 3.08`. One worker
process (`cooker worker`, started automatically by the first submit) runs jobs one at a time, because there is one GPU.
ComfyUI and headless Blender are only ever called by the worker, so a click in the add-on and an agent's run never
collide. `cooker jobs`, `cooker cancel <id>`, `cooker stop`.

**Claims.** Each shot is driven by the director, by the agent, or by nobody. `cooker claim 3.08 --by director`;
`release`. The agent's commands that change a shot (editing `shot.yaml`, submitting jobs for it) refuse on a shot the
director has claimed; the director can always act, on any shot. Autopilot off means agents may read, propose and talk,
but not submit jobs or edit shot files. Toggling is one button or one command, and takes effect for the next action.

**Safe edits to shot cards.** Changes go through `cooker shot set <unit> <key> <value>` (or the add-on's fields, which
call it). The write is compare-and-swap on the file's hash, so two writers can never silently overwrite each other; the
loser re-reads and retries. Comments and layout in `shot.yaml` are kept (round-trip YAML).

**The edit file.** While the add-on has `edit.blend` open it keeps a heartbeat in `sessions/`. Then headless
`edit build` and `edit sync` do not write the file; they post an event and the add-on applies the change live (reload a
strip, add review strips). With no session open, the headless scripts write it as in section 8.

**Approvals stay with the director.** The add-on records `by: director (studio)`. An agent may record a decision only
with the director's verbatim words, as `by: director (via <agent>)`. Agents may add `note` records of their own as
`by: <agent>`, never `approved` or `rejected`. Revising an approval is a new record; the gates already make later stages
stale when an earlier one changes.

**Events.** Every job start, finish and failure, approval, claim and mode change is appended to `events.jsonl`. The
add-on refreshes from it; an agent follows it with `cooker events --since <n>` instead of polling files.

## 16. Agent API (accepted, ADR-024)

Three levels over the same functions, so any agent can drive the kit as well as the director can:

1. **CLI with JSON.** Every command takes `--json` and prints one JSON document with a stable schema. Exit codes: 0 done,
   1 error, 2 blocked by a gate, 3 blocked by a claim or autopilot off, 4 the shot card changed since it was read. Any agent with a shell can use it: Cursor, a
   coding agent in a terminal, a local model with a shell tool.
2. **Python.** `media_cooker.api`: `status()`, `shot()`, `set()`, `submit()`, `jobs()`, `events()`, `approve()`,
   `claim()`. The CLI and the add-on's JSON calls go through it.
3. **MCP server.** `cooker mcp` (stdio, `mcp 1.x` & `2.x`) exposes 25 tools (`status`, `shot_get`, `shot_set`, `media`,
   `view`, `inspect_crop`, `claim`, `release`, `submit`, `job`, `jobs`, `cancel`, `stop`, `note`, `decide`, `preflight`,
   `propose`, `proposals`, `review`, `review_verdict`, `reviewer_config`, `events`, `song`, `skill_list`, `skill_get`)
   plus `cooker://skill`. Can be registered once globally and resolves `<repo>` or `<repo>/production/project.yaml`
   dynamically so film workspaces never need `media_cooker` source open in the IDE.

`cooker status --json` always includes the single next action and why, so a small model can work step by step without a
long context. Gates, claims and autopilot are enforced below the API, so no client, however capable, can skip a
checkpoint or override the director.

**Lessons become checks.** Each failure that cost a round becomes a default or a refusal in code, listed in
`pipeline/LESSONS.md` (failure, rule, where enforced). From 3.07: a head turn with no end frame is refused at the book
(LTX continues the starting gaze); stills with a visible face are reframed to the board by default (Qwen recomposes);
every location has a landmark line (the wrong bridge); region fixes protect the subject's pixels (the bridge seams).

**Build order for this part.** Done: (0), (1) except ComfyUI import, (2), (3) except mask-and-fix and Open in ComfyUI. (0) The kit gets its own environment, `pipeline/.venv` (PyYAML, Pillow, ruamel.yaml for
comment-keeping writes, the MCP SDK), used by `pipeline/bin/cooker`; the system Python is left alone. (1) Core: `--json` everywhere, jobs and worker, claims and autopilot, events,
`shot set`, ComfyUI import. (2) `media_cooker.api` and the MCP server, which are thin. (3) The add-on, panels in the order of
the table. (4) The 3.07 lessons as checks. Then 3.08 through the add-on, with the `talk` adapter (InfiniteTalk) as the
only new generation code.

## 17. Songs (built 2026-11-11, from Big Man's Trouble)

A project's `kind` in `project.yaml` is `film` (the default; nothing below applies), `song`, or `music_video` (the song
first, then picture cut to it). `cooker new <folder> --kind song` writes the project. Music only switches on for those
kinds or when a `songs/` folder exists, so a film project's status, gates and MCP instructions are unchanged.

**The method** is the one Big Man's Trouble was finished with (4 rounds, 15 renders): YuE2 in ComfyUI
(pytraveler/YuE2-ComfyUI) writes an ABC score first and then performs it, so the score is the lever. A song is made in
rounds of at most four takes; every round stops for the director's verdict; one documented change per round.

| # | Checkpoint | Scope | Approves (hashed) |
| --- | --- | --- | --- |
| M1 | brief | `song:<id>` | `song.yaml` (style tags, seed, options) and the lyrics |
| M2 | go | `song:<id>/rNN` | `round.yaml` (the round's one change) and every score or source take it uses |
| M3 | verdict | `song:<id>/rNN` | one take, in the director's words: approved = close, rejected = not close |
| M4 | final | `song:<id>` | the picked take, or its same-take lift |

Rules in code (`songs.py`): no render before M1 and the round's M2; a render reads a saved score, never a re-plan (Plan
Batch is not reproducible past index 0); four takes a round, none overwritten; no new round until every take has a
verdict; a third round after two with nothing called close is refused; Edit Track retakes only on a take called close,
with YuE2's `.song` kept beside each take and restored if the pack's store has rotated it out; `lift` only on the
M4 pick, from that take's own stem, no limiter, peak −1 dBFS; nothing mixes audio from two takes; YuE2 downloads are
forced off unless `music.allow_downloads` is true.

**Commands:** `cooker song <action> <id>` with `new check doctor transcribe plan round tempo render retake words stems
lift archive barmap session`; the GPU and headless-Blender ones (`transcribe plan render retake words stems archive
session`) are jobs in the one queue. `song doctor` checks, read-only, ComfyUI's version, the YuE2 nodes and checkpoint,
the song store, ffmpeg and the DAWs; on a GPU under 20 GB it says to set `music.options` `low_vram`/`offload`. MCP: the
`song` tool. Skill: `skills/music-pipeline/SKILL.md`.

**DAWs** (`media_cooker/daws/`): `song session` lays the final take's stems (vocals, instrumental or the Demucs
four, the take itself muted for reference) on the song's tempo with section markers, writes a DAW-neutral
`session.json`, the DAW's own file, and with `--render` a mix trimmed to the song's length. Reference integrations:
the Blender VSE (`blender/song_session.py`; the render mixes the strips as the director left them, because
`sound.mixdown` writes one buffer in background mode) and LMMS 1.2 (`lmms render`). Another DAW is one module with
`binary`, `build` and `render`. `song barmap` writes bar and section times for cutting picture to the song.

**Left out on purpose:** ACE-Step, SVC, stem stitching and LMMS-assembled arrangements of separate generations (the
v5–v11 churn); the a-cappella cadence splice (the director never picked a spliced take) and ASR line locating (a
locator only, and it needs Whisper in ComfyUI's venv). Tests: `pipeline/tests/test_songs.py`.

## 18. Video lessons in code (built 2026-11-11)

The reasons are in `LESSONS.md`. All of it is opt-in or only fires on a failure, so a project that sets none of the
new fields renders exactly as before.

- **Identity** (`identity.py`): cast fields `identity`, `identity_wide` and `silhouette` are appended to take prompts
  (and shown in the prompt book); wide shots (`size: wide`, or a framing that starts Wide/WS/Long/Establishing) get the
  short text and the silhouette; stills of wide shots get the silhouette after the canon.
- **Close-ups** (`still.from_still`): `still_from: <unit>` makes that unit's approved C5 still Picture 1, no board
  render, drawn at the unit's own size.
- **Guards** (`guards.py`): black or flat stills and takes go to `_void/` with a restart-then-one-change note; at most
  4 seeds a run; 8 candidates since the director's last word on C5/C7 with no pick is refused until a note is
  recorded; `Comfy.run` refuses paid API nodes unless `allow_paid_nodes` is `true` or lists the node class, and download
  switches unless `allow_downloads: true`. Both are off by default.
- **Canon versions** (`decisions.canon`): a C3 approval records a 16-hex version of the cast block and its reference
  pictures; a change shows C3 as `changed`. Older records have no version and are read as before.
- **Inpaint** (`adapters/inpaint.py`): boxes are checked against the image size; `tight=True` pastes back only the
  pixels the model changed.
- **Studio**: the Song panel; in a music video, Put Song in This Edit (channel 5, section markers) and Snap Cuts to
  Bars. The Dataset panel (`dataset_ui.py`, shown in every project that is not `kind: song`) runs the `dataset`
  actions and D1 approvals; the Takes panel's Beat effects box runs `fx glow|warp` per unit in a music video.
- **Datasets** (`datasets.py`, `cooker dataset new|batch|sheet|check|export`): `datasets/<name>/` with
  `dataset.yaml` (cast, trigger, control anchor, caption rules, coverage axes), `batches/bNN/` of candidates with
  captions, numbered `contact/bNN.jpg` sheets and `rejected/`. Each image is screened at **D1** (`dataset:NAME/bNN`,
  hashed); a rejection moves the image and caption to `rejected/`; the approval records the canon version, so a new
  canon holds back every image screened under the old one until it is screened again. `check` advises on captions
  (trigger first, required groups such as eye state, canon words that should bind to the trigger) and counts
  coverage over approved captions; `export` needs C3 approved and copies images, captions, the control image per
  pair and a manifest with each screening note. Candidates come from any route; Cooker never screens.
- **Beat effects** (`beats.py`, `pipeline/fx/`, `cooker fx glow|warp <unit>`): the unit's card gives `song_at` (and
  `song:` if there are several songs); the song needs M4 and a bar map. `glow` pulses bright line work on the beats
  (full on downbeats) in the frame, a mask, or the chest from DWPose keypoints, only on the unit's C7-approved take;
  the `_glow` file is a new take the director approves at C7 before `conform` uses it. `warp` retimes reference
  footage so its movement accents land on beats, for a pose-driven take. The scripts need cv2, numpy and scipy:
  `video.fx_python`, else ComfyUI's venv. DWPose is refused if its models are not already on disk.

Tests: `pipeline/tests/test_lessons.py`, `pipeline/tests/test_datasets_fx.py`.

## 19. Agency after Big Man's Trouble (built 2026-11-23)

- **`where` / `media.lineage`:** humans and agents share one map of files; polish under `polish/`; cut reads `edit/`.
- **`reviewer` (default on) + `review` + `check`:** fail-closed Checker gate (local Ollama or OpenAI/Anthropic/Gemini vision, configurable by director or agent) + general defect audit + C7 take review + provenance hashing + pre-flight check; never writes director approvals. Skill `film-review`.
- **`review --present` (ADR-025):** taste memory from the card + `decisions.log`; hard present-gate heuristics (board-like
  stills, face on `face_visible: false`, missing `still_refs` / preserve paths); optional Ollama vision. `may_present`
  gates showing the sheet; `may_approve` stays false. Jobs emit `COOKER REVIEW` when reviewer is on.
- **`claim --note`:** handoff text when the director works in Blender/Comfy/elsewhere.
- **`voice pack`:** export cast voice refs for the next project.
- **Deferred (needs director OK or more design):** queued upscale job into `polish/`; automatic VSE fps retime; Studio UI buttons for where/reviewer (CLI/MCP/API are enough for agents today).
Tests for this section: `pipeline/tests/test_agency.py`.

## 20. Architecture Governance, Standalone Core & Deterministic Baseline (ADR 0001–0011)

Media Cooker is governed by an append-only ADR + PRD + System Map chain inside `docs/`:
- **`docs/SYSTEM_MAP.md`** — Layer boundaries, non-negotiable invariants, and the 5-step governance update protocol.
- **`docs/architectural-decisions/`** (`0001`–`0011`) — Authoritative engine architecture decisions.
- **`docs/product-requirements/`** — Requirement contracts (`REQ-PIPE-*`, `REQ-REV-*`, `REQ-GOV-*`) linked to automated tests.

Key structural contracts enforced by `tests/test_architecture_invariants.py`:
- **Zero project hardcoding (`ADR 0002`):** `media_cooker/` and `skills/` contain no film-specific paths, cast prose, prop keywords, or chroma assumptions. Specialized still routes and post-stages are explicit opt-in only.
- **Project metaprompts & versioned recipes (`ADR 0003`):** Projects declare custom prompt templates and still recipes in `<project>/metaprompts/stills.yaml` and custom/override ComfyUI graphs in `<project>/recipes/*.json`; Cooker ships frozen v1 recipes in `media_cooker/recipes/`.
- **Declarative review rubrics (`ADR 0004`):** Projects declare review thresholds, preserve matte colors, domain taste themes, and `vision_rubric_notes` in `<project>/metaprompts/review.yaml`; Cooker executes them inside the fail-closed present gate.
- **Modular composable skills (`ADR 0005`):** `skills/film-pipeline/`, `film-review/`, `music-pipeline/`, `record-decision/`, `cooker-visual-qc/`, `cooker-critic/`, `cooker-diagnose/`, `cooker-project-authoring/`, and `cooker-retrospective/`.
- **Standalone core, peer interfaces & deterministic baseline (`ADR 0006`):** `media_cooker.api` + `.media-cooker/events.jsonl` serve Blender Studio (`director (studio)` + Studio Chat LLM `director (via agent:studio-chat)`), MCP (`agent:mcp`), CLI, and future UIs identically. Approving `C1` hashes `project.yaml`, `metaprompts/*.yaml`, and `recipes/*.json`; non-director agents are blocked from mutating Ring-2 sampler/workflow keys via `shot_set` and submit structured improvement proposals via `propose` (`.media-cooker/proposals.jsonl`).

