# Lessons

What earlier projects cost to learn, so the next one doesn't pay again. Each line says where it came from and, if
Cooker enforces it, where. Everything else is a working rule for whoever drives Cooker.

## Judging

- **The director's eye and ear are the only judge.** Face similarity, ASR and pitch metrics locate problems; they never
  call a take good. (Seam Allowance, Big Man's Trouble.)
- **Every decision is recorded in the director's words.** `decisions.log`, append-only. (All projects.)
- **The canon changes only by the director, and each version is kept.** A C3 approval records a version of the cast
  block and its reference pictures; changing either reopens C3. (Àtàndá `CHARACTER.md` v1 to v1.4; `decisions.canon`.)

## Stopping

- **At most 4 candidates a run.** Then stop and show them. (`guards.rounds`, `songs.MAX_TAKES`.)
- **8 with no pick means diagnose.** After 8 stills or takes since the director last spoke on that checkpoint, Cooker
  refuses more until the diagnosis and the one change are recorded as a note. (`guards.rounds`.)
- **Two rounds with nothing close, stop.** Songs refuse a third round. (`songs.py`.)
- **One change per round,** named, against the take it descends from. (Big Man's Trouble.)

## Failures

- **Black or flat output is a NaN, not a take.** It is moved to `_void/` at once. (Àtàndá NaN hunt; `guards.void`.)
- **A long-running ComfyUI process gives false failures.** After a void, restart ComfyUI (ask first), then rerun one
  seed with nothing else changed. Change one thing at a time after that.
- **No paid nodes, no downloads** without the director's permission for that call. `Comfy.run` refuses ComfyUI API
  nodes unless `allow_paid_nodes` opts in (`true`, or a list of node classes), and any download switch unless
  `allow_downloads: true`. Both are off by default. (`guards.graph`.)

## Identity

- **Say who it is in every video prompt.** A video model forgets a face it saw only in the first frame. Cast fields
  `identity` (full) and `identity_wide` (short) are appended to take prompts. (Claudia; `identity.py`.)
- **At a distance, the face doesn't survive; the silhouette does.** `silhouette:` lists what must read at thumbnail
  size; wide shots get it in stills and takes. (Claudia's distance set.)
- **Still LoRA and video LoRA are different files for different models.** Qwen stills use `cast.<name>.lora` (~0.55
  with locked references — 1.0 overwrites detail; Lola v2). LTX i2v takes need `cast.<name>.video_lora` (Lola:
  `lola_ltx25_i2v_v1_000001500.safetensors` @ 0.75). The still LoRA is never loaded into LTX; approved start/end
  stills alone do not hold face/hair on a track (1.06 C7). `takes.py` loads `video_lora` automatically and warns
  when it is missing. (Supersedes ADR-020's "don't train a video LoRA" for LTX i2v; still-LoRA-only remains true
  for Wan/older paths that relied on close framing alone.)
- **Tiny mid-frame props invent themselves.** LTX only image-guides start (+ optional end). A ~2% object (calabash
  on `table_pot`) is free mid-roll and completes as teapot/kettle; prompt bans do not fix it. Use `take.preserve`
  with a `#00FF00` ID matte so Cooker injects mid-roll guides (`adapters/preserve.py`). (Seam Allowance 1.06.)

## Making pictures

- **A close-up is an edit of its wide frame,** drawn at full size. Never crop a 720p take and scale it up.
  `still_from: <unit>` makes the approved wide still Picture 1. (Claudia.)
- **Fix the source, never patch video frames.** Fix the still and re-take; frame patches flicker. (Claudia; the
  failed Àtàndá mask-detail pass.) Cooker has no frame-patching command on purpose.
- **Polish is opt-in and separate.** Upscale/glow live under `shots/<id>/polish/` (or a named delivery folder), never
  overwrite `takes/`. Trial one unit before a batch. Aggressive generative “mask detail” washed and jittered Àtàndá;
  RealESRGAN x2plus was the milder local enlarge. Missing facet detail in the take is a generation problem, not an
  upscaler fix. (`handoff.polish_dir`; Big Man's Trouble cut v2.)
- **Lock fps when the project starts** (`project.yaml` `fps`). Changing scene fps late desyncs a frame-laid cut from
  real-time audio. True retiming means scaling every strip by new/old **and** deciding hold vs interpolate on 16→24
  media. (`cooker where` prints the fps note; Big Man's Trouble.)
- **Path-only media swaps on the cut.** Point VSE strips at new files without recreating them so in/out, offsets and
  effects stay. Never headless-save `edit.blend` while the director's Studio session is open (`status.edit_sessions`).
  (Big Man's Trouble Blender overwrite.)
- **An edit model copies its input image.** To change a shape, rough the new shape into the source; a rough drawing
  is followed only at full strength. (Àtàndá shoe fixes.)
- **Paste back only what changed.** `inpaint.run(..., tight=True)`. (Shoe fixes.)
- **Read the image's size before setting any coordinates.** `inpaint.check_boxes`. (Shoe fixes.)
- **Unmasked `denoise=1.0` on multi-element cast + secondary-figure shots trades room flatness for camera/identity drift.** Low guidance hugs flat 3D lighting; high guidance shifts camera framing toward cross-angle `still_refs` and leaks cast identity onto background mannequins. Separate room resurfacing from ID-masked subject repaint via a declared project recipe (`still_recipe`), as `finish.py` + `repaint.py` did. (`preflight` multi-element & exposure warnings; Seam Allowance 2.01.)

## Datasets

- **The director screens every image.** A drifted image is rejected and moved to `rejected/`, never fixed by its
  caption. (Àtàndá dataset; D1.)
- **Captions name only what varies** (framing, angle, pose, setting, light, eye state); the fixed identity binds to
  the trigger. `dataset check` warns on canon words in a caption.
- **A new canon re-opens screening.** The Àtàndá canon went v1 to v1.4 during the dataset; an image approved under
  v1.2 is held back from export until screened against v1.4.
- **Fill gaps against a coverage grid,** not by feel: `dataset check` counts each axis value over the approved set.

## Music

- **One generation is one song.** Never stitch, layer or crossfade separate generations. Fix lines inside the song
  with Edit Track. (Big Man's Trouble v5–v11 churn.)
- **The score is the lever.** A render reads a saved score, never a re-plan. Tempo past +8% sounds uncanny.
- **Polish is same-take only:** a voice lift uses that take's own stem, no limiter. (`songs.lift`.)
- **Cuts land on bars.** `song barmap`, then in Blender: Put Song in This Edit, Snap Cuts to Bars.
- **Motion lands on beats.** Retime the reference so its accents fall on beats (`cooker fx warp`), and put
  beat-synced light in post on the picked take (`cooker fx glow`), never in the generation. (Big Man's Trouble.)
- **Voice kits are references, not clones.** `cooker voice pack <cast>` copies `casting/<cast>/voice` (and
  `cast.<name>.voice` / `voice_style`) into a reusable folder. YuE2 still regenerates from style + refs.
  (Àtàndá voice pack.)

## Agency (director ↔ agents)

- **`cooker where <shot|file>`** lists absolute paths for manual work in Blender, ComfyUI or a file manager.
- **`cooker claim <shot> --note "…"`** means the director has the reins; agents must not change that shot.
- **`cooker autopilot off`** — agents may read and propose only.
- **`cooker reviewer on|off`** (default **on**, director-only to toggle) — after stills/takes Cooker writes `.media-cooker/reviews/<shot>.json`
  and prints `COOKER REVIEW` with `may_present` / `fix_hint` (ADR 0004). Agents run `cooker review <shot> --present`
  before showing a sheet; if `may_present` is false, do not present — one diagnosed card change + re-queue (stop rules),
  or ask the director. The reviewer **never** records approved/rejected. Skill: `skills/film-review/`.
- **Baseline stability beats mid-shot improvisation.** `C1` hashes `project.yaml`, `metaprompts/*.yaml`, and `recipes/*.json` (`decisions.baseline`), and `shot_set` refuses non-director sampler/workflow overrides (`ADR 0006`). When repeated scripting or `retrospective_required` (`>=2` holds) appears, record `cooker propose` and inform the director instead of mutating the baseline mid-shot. Skill: `skills/cooker-retrospective/`.

## Not built yet (each needs a download the director has not approved)

- A multi-reference video route: the design sheet beside the first frame (Backlot's H3 Ref2VA).
- An upscale **job** wired through the queue into `polish/` (local ESRGAN/x2plus or SeedVR2 when weights exist).
- Pose-driven performance from reference footage (Wan I2V + UniAnimate).
- Automatic edit retime (× fps ratio) when the director deliberately changes project fps.
