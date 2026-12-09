# Music pipeline

Make songs strictly through Cooker (`cooker song ...`, `api.song`, or the MCP `song` tool). Never call ComfyUI or a DAW yourself. Start with `status`: `status.next` names the song, checkpoint, job and the one next action.

**The director's ear is the only judge.** Never call a take good, fixed or passing from ASR, pitch or loudness numbers. Say what was made and where it is; the director decides.

- **M1 brief** (`song:<id>`): `song new <id>`, fill `song.yaml` and `lyrics.txt`, run `song check <id>`, show the director the style, lyrics and warnings. Approve M1 only with their words, listing `songs/<id>/song.yaml` and the lyrics file. Changing either later needs M1 again.
  - Style: short comma tags in the order genre, instruments, vocal, language, BPM, about 25 words. No sentences, no key (use `options.transpose`), no "Afropop".
  - Lyrics: only `[Verse] [Chorus] [Bridge] [Intro] [Outro]`; tags are structure, never delivery. Rap lines are full 10–16 syllable couplets, hooks 6–8. Two `[Verse]` in a row merge.
- **Round 1:** `song plan <id>` (scores, no audio). Show the scores the round will render. **M2 go** (`song:<id>/r01`) lists `round.yaml` and every score it uses.
- **Takes:** at most 4 per round. `song render <id> --take A --score <saved score>`; a render always reads a saved score, because re-planning gives different scores. Then **stop** and hand the takes over. Record each verdict as **M3** for `song:<id>/rNN` with the director's words and the take file: approved = close, rejected = not close.
- **Next round:** `song round <id> --change "<the one lever, from the verdict>"`. One change per take against its source:
  - Words lost in a take the director liked: `song stems`, then `song retake --source <take> --bars lo-hi` (bars from 0, end excluded, start one bar early). A plain retake first; respell (`song words --line 'N|lo-hi|text'`) only if it fails.
  - Pace: `song tempo --score <score> --bpm N`. On Big Man's Trouble +8% stayed natural; +15% sounded uncanny.
  - Fixed inside a round: `max_seconds`, `cot`, lyrics and style. Change them only as the round's one change, with M1 again.
  - Two rounds in a row with no take called close: stop and write a diagnosis instead of a third round. Cooker refuses the third.
- **M4 final** (`song:<id>`): the director picks a take. Only then: `song lift` (raise the voice with that take's own stem, no limiter, peak −1 dBFS; the director approves M4 again if they want the lift), `song archive`, `song barmap`, `song session --daw blender|lmms [--render]`.
- **Never:** splice, layer, crossfade or blend audio from different takes; a session holds the stems of one take only. No paid services, no installs, no downloads: `song doctor` reports what is missing and the director installs it.
- `song doctor` before the first render on a machine. On a GPU under 20 GB set `music.options` `low_vram: true` and `offload: "on"` in `project.yaml`.
- Cooker talks to ComfyUI on localhost; run it where localhost is reachable (outside a sandbox).
