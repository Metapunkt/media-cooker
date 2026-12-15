"""`cooker mcp`: the kit as an MCP server (stdio), so any MCP client can drive it as the director can.

The actor is COOKER_ACTOR (default agent:mcp). Gates, claims and autopilot are enforced in api.py, below every tool.
"""
import io
import os

from . import api
from .harness import route

INSTRUCTIONS = """Media Cooker — The Generative Media Kit. A film is made shot by shot through checkpoints: C1 brief, C2 script
and voice, C3 cast, then per unit C4 board, C5 stills, C6 go (prompt book), C7 takes, and C8 the cut.
Start with status: it gives the single next action and why. Generation (block, stills, takes) is a job in one shared
queue; submit returns at once, then follow it with job or events. Look at contact sheets with view.
Approvals belong to the director: call approve only with the director's own words, verbatim, as the note. Your own
remarks are verdict "note". If a tool says a shot is claimed or autopilot is off, stop and ask the director.
Use where to list absolute paths when the director (or you) will open a still/take in Blender or ComfyUI.
If status.reviewer is on, after stills/takes read COOKER REVIEW / COOKER HOLD / COOKER SHOW (or review present=true).
If may_present is false (action hold), do not show the sheet — apply fix_hint via cooker stills/takes (≤4 seeds) or
ask the director. Never paste-patch candidates. may_approve is always false; never self-approve.

""" + route()

SONG_INSTRUCTIONS = """Cooker — songs. A song goes through M1 brief (song:ID), then rounds of at most four takes: M2 go
(song:ID/rNN) before rendering, M3 a verdict per take, and M4 the director's final pick. Start with status: it gives the
single next action and why. Use the song tool; actions that use the GPU return a job, followed with job or events.
Approvals and verdicts belong to the director: call approve only with their words, verbatim, as the note.

"""


def build(project_path=None):
    import functools

    from mcp.server.mcpserver import Image, MCPServer
    from mcp.server.mcpserver.exceptions import ToolError

    from . import gates
    from .runtime import ClaimError

    p = api.project(project_path)
    actor = os.environ.get("COOKER_ACTOR", "agent:mcp")
    kind = p.config.get("kind", "film")
    instructions = INSTRUCTIONS if kind == "film" else SONG_INSTRUCTIONS + route(kind)
    server = MCPServer("media_cooker", title="Media Cooker — The Generative Media Kit", instructions=instructions)
    reasons = ((gates.GateError, "blocked by a gate"), (ClaimError, "blocked by a claim or autopilot off: ask the director"),
               (api.ConflictError, "the shot card changed: shot_get again"),
               ((LookupError, ValueError, OSError, RuntimeError), "error"))

    def tool(fn):
        @functools.wraps(fn)
        def guarded(*args, **kwargs):
            try:
                return fn(*args, **kwargs)
            except Exception as e:
                why = next((r for t, r in reasons if isinstance(e, t)), None)
                if why is None:
                    raise
                raise ToolError(f"{why}: {e}") from e
        return server.tool()(guarded)

    @tool
    def status(shot: str | None = None) -> dict:
        """Checkpoint states per unit, claims, autopilot, active jobs, and the single next action with why."""
        return api.status(p, shot)

    @tool
    def shot_get(shot: str) -> dict:
        """A shot card (shot.yaml) as data, with the hash to pass to shot_set as expect."""
        return api.shot_get(p, shot)

    @tool
    def shot_set(unit: str, key: str, value: str, expect: str | None = None) -> dict:
        """Set one value in a shot card. key is dotted relative to the unit (take.prompt, camera.lens_mm, take.seeds);
        value is YAML text ("0.7", "[1, 2]", "a prompt"). Pass expect (hash from shot_get) to refuse if it changed."""
        return api.shot_set(p, unit, key, value, actor, expect)

    @tool
    def submit(kind: str, shot: str, seeds: str | None = None, sheet_only: bool = False) -> dict:
        """Queue a job: kind is block (board frames), stills (start-frame candidates) or takes (video takes, after C6).
        shot is a shot or unit id. seeds like "1,2,3,4". Returns the job; follow it with job or events."""
        args = []
        if seeds:
            args += ["--seeds", seeds]
        if sheet_only:
            args.append("--sheet-only")
        return api.submit(p, kind, shot, args, actor)

    @tool
    def jobs(all: bool = False) -> list:
        """The job queue: active jobs, or every job with all."""
        return api.jobs_list(p, active_only=not all)

    @tool
    def job(id: str, log_tail: int = 20) -> dict:
        """One job, with the last lines of its log."""
        j = api.job(p, id)
        log = p.root / j["log"]
        j["log_tail"] = log.read_text(encoding="utf-8").splitlines()[-log_tail:] if log.is_file() else []
        return j

    @tool
    def cancel(id: str) -> dict:
        """Cancel a queued or running job."""
        return api.cancel(p, id, actor)

    @tool
    def events(since: int = 0) -> list:
        """Everything that happened after event number since: jobs, decisions, claims, edits, mode changes."""
        return api.events(p, since)

    @tool
    def book(shot: str) -> dict:
        """Write the prompt book for a shot (what C6 approves), with the GPU time it will cost."""
        from . import book as book_mod
        from .runtime import Runtime
        units = api.units_for(p, shot)
        Runtime(p).check(actor, "write prompt books", units[0].shot)
        path = book_mod.write(p, units)
        return {"book": p.rel(path), "text": path.read_text(encoding="utf-8")}

    @tool
    def approve(checkpoint: str, scope: str, note: str, files: list[str] | None = None,
                verdict: str = "approved") -> dict:
        """Record a decision. approved/rejected only with the director's words verbatim as note (recorded as
        'director (via you)'); verdict note for your own remarks. scope: project, cast:NAME, scene:N or shot:ID.
        C5 and C7 approvals list the approved files (paths relative to the project)."""
        return api.approve(p, checkpoint, scope, note, files or [], verdict, actor)

    @tool
    def log(n: int = 20) -> list:
        """The latest decisions."""
        return api.log(p, n)

    @tool
    def conform(shot: str) -> list:
        """Copy each unit's approved take to its fixed edit path for the Blender cut."""
        return api.conform(p, shot, actor)

    @tool
    def claim(shot: str, note: str | None = None) -> dict:
        """Claim a shot so you drive it; refused if the director holds it. note: what you are doing by hand."""
        return api.claim(p, shot, actor, note=note)

    @tool
    def release(shot: str) -> dict | None:
        """Give a shot you claimed back."""
        return api.release(p, shot, actor)

    @tool
    def where(target: str) -> dict:
        """Paths to open for manual work on a shot, unit, still, or take (Blender, ComfyUI, files)."""
        return api.where(p, target)

    @tool
    def media(shot: str) -> dict:
        """Board frames, stills and takes for a shot, with approvals and polish/edit lineage."""
        return api.media(p, shot)

    @tool
    def reviewer(state: str | None = None) -> dict:
        """Show or set the objective reviewer (on|off). Default off. Director only to change."""
        on = None if state is None else state == "on"
        return {"reviewer": api.reviewer(p, on, actor)}

    @tool
    def review(shot: str, present: bool = False, vision: str = "auto") -> dict:
        """Check a shot against objectives / taste memory. Never approves.
        present=true runs the pre-present gate (may_present, fix_hint, candidates).
        vision: auto|on|off with present. If may_present is false, do not show the sheet; apply fix_hint or ask."""
        v = None if vision == "auto" else (vision == "on")
        return api.review(p, shot, present=bool(present), vision=v)

    @tool
    def voice_pack(cast: str, out: str | None = None) -> dict:
        """Pack casting/<cast>/voice refs into a reusable kit folder."""
        return api.voice_pack(p, cast, out=out)

    @tool
    def song(action: str, song: str | None = None, options: dict | None = None) -> dict:
        """A song action. action: new, check, doctor, transcribe, plan, round, tempo, render, retake, words, stems,
        lift, archive, barmap, session. options by action: new {title}; plan {count}; round {change};
        tempo {score, bpm}; render {take, score}; retake {take, source, bars: ["12-16"], seed};
        words {take, source, line: ["N|lo-hi|text"], seed}; stems {file}; lift {file, db, presence};
        barmap {offset}; session {daw: blender|lmms, render}. GPU actions return a job."""
        from . import songs
        opts = options or {}
        unknown = set(opts) - set(songs.ACTIONS.get(action, (None, {}))[1])
        if unknown:
            raise ValueError(f"{action} takes no option {', '.join(sorted(unknown))}")
        return api.song(p, action, song, actor, **opts)

    @tool
    def dataset(action: str, name: str, options: dict | None = None) -> dict:
        """A LoRA dataset action. action: new {cast, trigger}, batch, sheet {batch: "b01"}, check, export {out}.
        Screening is the director's: approve D1 dataset:NAME/bNN with their words, one file per image."""
        from . import datasets
        opts = options or {}
        unknown = set(opts) - set(datasets.ACTIONS.get(action, ({}, ""))[0])
        if unknown:
            raise ValueError(f"{action} takes no option {', '.join(sorted(unknown))}")
        return api.dataset(p, action, name, actor, **opts)

    @tool
    def fx(effect: str, unit: str, options: dict | None = None) -> dict:
        """A beat effect for a music video. effect glow {take, region: frame|chest, mask, gain, threshold}: on the
        unit's C7-approved take; the result needs its own C7 approval. effect warp {ref, start, frames, fps, mirror}:
        reference footage retimed to the beat. The unit's card needs song_at."""
        return api.fx(p, effect, unit, actor, **(options or {}))

    @tool
    def view(path: str, max_size: int = 1600) -> Image:
        """Look at an image in the project (contact sheet, board, still, frame), scaled to max_size."""
        from PIL import Image as PImage
        f = (p.root / path).resolve()
        if p.root not in f.parents or not f.is_file():
            raise FileNotFoundError(f"no image {path} in the project")
        im = PImage.open(f).convert("RGB")
        im.thumbnail((max_size, max_size))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=88)
        return Image(data=buf.getvalue(), format="jpeg")

    return server


def run(project_path=None):
    build(project_path).run("stdio")
