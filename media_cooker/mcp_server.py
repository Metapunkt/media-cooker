"""MCP server on stdio so an agent in Claude Code, Cursor or Codex can steer a project without reading Python files."""
import importlib
import os
from pathlib import Path
import sys

from . import api
from .harness import route

_PKG_ROOT = Path(__file__).resolve().parent
_RELOAD_ORDER = (
    "media_cooker.project",
    "media_cooker.runtime",
    "media_cooker.comfy",
    "media_cooker.recipes",
    "media_cooker.guards",
    "media_cooker.decisions",
    "media_cooker.gates",
    "media_cooker.proposals",
    "media_cooker.workspace",
    "media_cooker.blocking",
    "media_cooker.preflight",
    "media_cooker.review",
    "media_cooker.adapters.still",
    "media_cooker.adapters.i2v",
    "media_cooker.adapters.talk",
    "media_cooker.stills",
    "media_cooker.takes",
    "media_cooker.approval_web",
    "media_cooker.api",
)
_MTIMES: dict[str, int] = {}


def _scan_pkg_mtimes() -> dict[str, int]:
    out: dict[str, int] = {}
    for p in _PKG_ROOT.rglob("*.py"):
        if "__pycache__" in p.parts:
            continue
        try:
            out[str(p)] = p.stat().st_mtime_ns
        except OSError:
            pass
    return out


def hot_reload_if_stale() -> list[str]:
    """Reload changed media_cooker submodules in-place so long-lived MCP workers pick up edits immediately."""
    global api, _MTIMES
    cur = _scan_pkg_mtimes()
    if not _MTIMES:
        _MTIMES = cur
        return []
    changed = {p for p, mt in cur.items() if _MTIMES.get(p) != mt}
    if not changed:
        return []
    _MTIMES = cur
    reloaded: list[str] = []
    # Stop approval_web HTTP server cleanly only if approval_web.py itself changed.
    aw_path = str(_PKG_ROOT / "approval_web.py")
    if aw_path in changed and "media_cooker.approval_web" in sys.modules:
        try:
            sys.modules["media_cooker.approval_web"].stop_server()
        except Exception:
            pass
    for mod_name in _RELOAD_ORDER:
        mod = sys.modules.get(mod_name)
        if mod is not None:
            try:
                importlib.reload(mod)
                reloaded.append(mod_name)
            except Exception:
                pass
    if "media_cooker.api" in sys.modules:
        api = sys.modules["media_cooker.api"]
    return reloaded


def build_server(project_path=None):
    try:
        from mcp.server.mcpserver import Image, MCPServer as ServerCls
    except ImportError:
        try:
            from mcp.server.fastmcp import FastMCP as ServerCls, Image
        except ImportError as e:
            raise SystemExit("The MCP server needs the 'mcp' package: pip install 'media-cooker[mcp]'") from e
    from mcp.types import ToolAnnotations

    def _ro(title: str) -> ToolAnnotations:
        return ToolAnnotations(
            title=title,
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        )

    def _write_idem(title: str) -> ToolAnnotations:
        return ToolAnnotations(
            title=title,
            readOnlyHint=False,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        )

    def _write_append(title: str) -> ToolAnnotations:
        return ToolAnnotations(
            title=title,
            readOnlyHint=False,
            destructiveHint=False,
            idempotentHint=False,
            openWorldHint=False,
        )

    default_path = project_path or os.environ.get("COOKER_PROJECT")
    _scan_pkg_mtimes()
    hot_reload_if_stale()

    def _proj(project: str | None = None):
        hot_reload_if_stale()
        return api.project(project or default_path)

    def _safe(tool_name: str, fn, **ctx):
        try:
            return fn()
        except (ValueError, LookupError, FileNotFoundError, OSError,
                api.ClaimError, api.ConflictError, api.gates.GateError) as e:
            out = {"status": "error", "tool": tool_name, "error": str(e)}
            out.update({k: v for k, v in ctx.items() if v is not None})
            return out

    mcp = ServerCls("media-cooker", instructions=route())

    @mcp.resource("cooker://skill")
    def skill() -> str:
        """How a film moves through Media Cooker: the checkpoints, the stops and the commands."""
        return route(_proj().config.get("kind", "film"))

    @mcp.tool(annotations=_ro("List Media Cooker skills"))
    def skill_list() -> list[dict]:
        """List all built-in Media Cooker procedural skills (film-pipeline, cooker-diagnose, cooker-retrospective, film-review, etc.)."""
        return api.skills_list()

    @mcp.tool(annotations=_ro("Read Media Cooker skill"))
    def skill_get(name: str) -> dict:
        """Read a built-in Media Cooker procedural skill by name without needing filesystem access to the Media Cooker repo."""
        return api.skill_get(name)

    @mcp.tool(annotations=_ro("Project status"))
    def status(project: str | None = None) -> dict:
        """Current state of the project: checkpoints, open proposals, retrospective_required, claims, running jobs and next move."""
        return _safe("status", lambda: api.status(_proj(project)))

    @mcp.tool(annotations=_ro("Read shot card"))
    def shot_get(shot: str, project: str | None = None) -> dict:
        """Read a shot's card, its units, their checkpoint states and any files already rendered."""
        return _safe("shot_get", lambda: api.shot_get(_proj(project), shot), shot=shot)

    @mcp.tool(annotations=_write_idem("Update shot card field"))
    def shot_set(shot: str, key: str, value: object, expected_rev: str | None = None,
                 by: str = "agent:mcp", project: str | None = None) -> dict:
        """Set a shot-local field on a shot card (dotted keys like still.start work). Routine technical steering knobs (`still_cfg`, `still_steps`, `still_lightning`, `still_denoise`, `still_lora_strength`, `still_cast_ref`) are autonomously tunable; structural keys (`still_workflow`, `still_subject_pass`, `still_style`, `still_size`) require `propose(...)`."""
        return _safe("shot_set", lambda: api.shot_set(_proj(project), shot, key, value, by=by, expect=expected_rev), shot=shot, key=key)

    @mcp.tool(annotations=_ro("Shot media manifest"))
    def media(shot: str, project: str | None = None) -> dict:
        """Return a shot's media manifest: board previews, numbered still candidates, contact sheets, takes, aside/held files, and `look` guidance."""
        return _safe("media", lambda: api.media(_proj(project), shot), shot=shot)

    @mcp.tool(annotations=_ro("View shot media image"))
    def view(shot: str, kind: str = "look", seed: int | None = None,
             max_size: int = 1280, project: str | None = None):
        """Return a shot's `look` image, `board`, `sheet`, or specific `still` (`seed=...`) as an inline Image for vision inspection."""
        p = _proj(project)
        info = api.media(p, shot)
        rel = None
        if kind == "look" and info.get("look"):
            rel = info["look"]["path"]
        elif kind == "board" and info.get("board"):
            rel = info["board"][-1]["path"]
        elif kind == "sheet":
            rel = (info.get("sheets") or {}).get("stills") or (info.get("sheets") or {}).get("board")
        elif kind == "still":
            stills = info.get("stills") or []
            if seed is not None:
                hit = next((s for s in stills if s.get("seed") == int(seed)), None)
                rel = hit["path"] if hit else None
            elif stills:
                rel = stills[-1]["path"]
        if not rel:
            raise LookupError(f"no {kind} image found for {shot} (seed={seed})")
        data, _ = api.inspect_crop(p, rel, box=None, max_size=max_size)
        return Image(data=data, format="jpeg")

    @mcp.tool(annotations=_ro("Inspect 1:1 image crop"))
    def inspect_crop(path: str, box: list[float] | None = None, compare_to: str | None = None,
                     max_size: int = 1200, project: str | None = None):
        """Return a 1:1 crop (or side-by-side comparison with `compare_to`) of any image inside the project (`box` is `[x0, y0, x1, y1]` in normalized 0..1 or pixel coords)."""
        data, _ = api.inspect_crop(_proj(project), path, box=box, compare_to=compare_to, max_size=max_size)
        return Image(data=data, format="jpeg")

    @mcp.tool(annotations=_write_idem("Claim shot lock"))
    def claim(shot: str, by: str = "agent:mcp", ttl: int = 1800, note: str = "", project: str | None = None) -> dict:
        """Claim a shot before generating for it so another agent or the studio does not collide with you."""
        _ = ttl
        return _safe("claim", lambda: api.claim(_proj(project), shot, by=by, note=note or None), shot=shot)

    @mcp.tool(annotations=_write_idem("Release shot lock"))
    def release(shot: str, by: str = "agent:mcp", project: str | None = None) -> dict:
        """Release a shot claim when finished."""
        return _safe("release", lambda: api.release(_proj(project), shot, by=by), shot=shot)

    @mcp.tool(annotations=_write_append("Submit render or conform job"))
    def submit(kind: str, target: str = "", seeds: str = "", passes: str = "", force: bool = False,
               wait_sec: float = 240.0, by: str = "agent:mcp", project: str | None = None) -> dict:
        """Run a render or pipeline job (`block`, `stills`, `takes`, `conform`, or `song`). Blocks up to `wait_sec` seconds by default (returning final status, `outcome`, and `log_tail` in one call); pass `wait_sec=0` to return immediately. If blocked by a gate/stop rule, returns `status='blocked'` with a one-click `approval_url`."""
        p = _proj(project)
        args = []
        if seeds:
            args += ["--seeds", seeds]
        if passes:
            args += ["--passes", passes]
        if force:
            args.append("--force")
        try:
            return api.submit(p, kind, target, args, by=by, wait_sec=wait_sec)
        except api.gates.GateError as e:
            msg = str(e)
            checkpoint = {"stills": "C5", "takes": "C7", "block": "C4"}.get(kind, "C5")
            for ck in ("C1", "C2", "C3", "C4", "C5", "C6", "C7"):
                if f"{ck} " in msg:
                    checkpoint = ck
                    break
            scope = "project" if checkpoint in ("C1", "C2") else (f"shot:{target}" if target else "project")
            verdict = "approved" if checkpoint in ("C4", "C6") and "stale" in msg.lower() else "note"
            req = api.request_approval(
                p, checkpoint, scope,
                verdict=verdict,
                note=f"Unblock {kind} for {target or 'project'}",
                summary=msg,
            )
            return {
                "status": "blocked",
                "error": msg,
                "checkpoint": checkpoint,
                "scope": scope,
                "decision_id": req.get("decision_id"),
                "approval_url": req["approval_url"],
                "cli_command": req["cli_command"],
            }
        except (ValueError, LookupError, api.ClaimError) as e:
            return {"status": "error", "error": str(e), "kind": kind, "target": target}

    @mcp.tool(annotations=_write_idem("Conform approved take to edit"))
    def conform(shot: str, by: str = "agent:mcp", project: str | None = None) -> dict:
        """Copy each C7-approved unit take for `shot` to its fixed edit path (`shots/<id>/edit/<unit>.mp4`) for the cut."""
        try:
            results = api.conform(_proj(project), shot, by=by)
            return {"status": "done", "shot": shot, "results": results}
        except (ValueError, LookupError, api.ClaimError) as e:
            return {"status": "error", "error": str(e), "shot": shot}

    @mcp.tool(annotations=_ro("Check render job status"))
    def job(job_id: str, tail: int = 40, wait_sec: float = 0.0, project: str | None = None) -> dict:
        """Check a background job (optionally waiting up to `wait_sec` seconds) and read its `outcome` + `log_tail`."""
        return _safe("job", lambda: api.job(_proj(project), job_id, tail=tail, wait_sec=wait_sec), job_id=job_id)

    @mcp.tool(annotations=_ro("List render jobs"))
    def jobs(active_only: bool = False, project: str | None = None) -> list:
        """List render jobs, newest first."""
        return api.jobs_list(_proj(project), active_only=active_only)

    @mcp.tool(annotations=_write_idem("Cancel running render job"))
    def cancel(job_id: str, by: str = "agent:mcp", project: str | None = None) -> dict:
        """Stop a running render job."""
        return _safe("cancel", lambda: api.cancel(_proj(project), job_id, by=by), job_id=job_id)

    @mcp.tool(annotations=_write_idem("Stop all running render jobs"))
    def stop(reason: str = "agent emergency stop", by: str = "agent:mcp", project: str | None = None) -> dict:
        """Emergency stop: cancel every running job and record the stop event."""
        return _safe("stop", lambda: api.stop(_proj(project), by=by, reason=reason))

    @mcp.tool(annotations=_write_append("Log agent observation note"))
    def note(checkpoint: str, scope: str, text: str, by: str = "agent:mcp", project: str | None = None) -> dict:
        """Leave an agent observation on the decision log (`verdict='note'`). Agents cannot approve or reject checkpoints on their own authority."""
        return _safe("note", lambda: api.approve(_proj(project), checkpoint, scope, text, verdict="note", by=by), checkpoint=checkpoint, scope=scope)

    @mcp.tool(annotations=_write_idem("Generate director approval link"))
    def request_approval(checkpoint: str, scope: str, verdict: str = "approved",
                         files: list[str] | None = None, note: str = "", summary: str = "",
                         project: str | None = None) -> dict:
        """Generate a one-click localhost `approval_url` for a director checkpoint approval (`C4`/`C5`/`C6`/`C7`) or hold-streak reset (`verdict='note'`)."""
        return _safe(
            "request_approval",
            lambda: api.request_approval(
                _proj(project), checkpoint, scope,
                verdict=verdict, files=files or (), note=note, summary=summary,
            ),
            checkpoint=checkpoint, scope=scope,
        )

    @mcp.tool(annotations=_ro("Wait for director browser approval"))
    def wait_approval(approval_id: str, wait_sec: float = 45.0, project: str | None = None) -> dict:
        """Block up to `wait_sec` seconds until the director clicks Approve/Reject on `approval_id` (`dec-...` or `prop-...`), returning immediately with the resolution payload once clicked."""
        return _safe(
            "wait_approval",
            lambda: api.wait_approval(_proj(project), approval_id, wait_sec=wait_sec),
            approval_id=approval_id,
        )

    @mcp.tool(annotations=_write_append("Record verbatim director decision"))
    def decide(checkpoint: str, scope: str, verdict: str, keep: str | None = None,
               files: list[str] | None = None, text: str = "", note: str = "",
               by: str = "agent:mcp", project: str | None = None) -> dict:
        """Record verbatim director `approved` or `rejected` decision when autopilot is on (pass exact director words in `text`/`note` and approved file path(s) in `files` or `keep` for file checkpoints)."""
        def _run():
            p = _proj(project)
            if not api.is_direct_director(by) and not api.autopilot(p):
                raise api.ClaimError("decide requires autopilot to be on when forwarding a decision via MCP")
            picked: list[str] = []
            if keep:
                picked.append(keep)
            for f in (files or ()):
                if f and f not in picked:
                    picked.append(f)
            body = text or note or verdict
            return api.approve(p, checkpoint, scope, body, files=picked, verdict=verdict, by=by)
        return _safe("decide", _run, checkpoint=checkpoint, scope=scope)

    @mcp.tool(annotations=_ro("Preflight shot audit"))
    def preflight(shot: str, project: str | None = None) -> dict:
        """Pre-flight audit of a shot BEFORE spending GPU: resolved sampler/workflow, negative_prompt, prompt word count, Picture 1..N mapping, board-vs-ref exposure check, retrospective status, and open director flags."""
        return _safe("preflight", lambda: api.preflight(_proj(project), shot), shot=shot)

    @mcp.tool(annotations=_write_append("Record baseline improvement proposal"))
    def propose(kind: str, summary: str, target: str = "", shot: str | None = None,
                evidence: list[str] | None = None, patch: dict | None = None,
                by: str = "agent:mcp", project: str | None = None) -> dict:
        """Record a baseline/harness improvement proposal (`recipe`, `metaprompt`, `skill`, `harness_primitive`, `canon`) for director review without mutating locked config mid-shot. Optionally include a structured `patch` (`shot_set`, `shot_sets`, `recipe`); returns a single-use localhost `approval_url` and `cli_command` to show the director."""
        return _safe(
            "propose",
            lambda: api.propose(
                _proj(project), kind, summary, target=target, shot=shot,
                evidence=evidence, patch=patch, with_approval_url=True, by=by,
            ),
            kind=kind, shot=shot,
        )

    @mcp.tool(annotations=_ro("List baseline proposals"))
    def proposals(status: str | None = None, project: str | None = None) -> list[dict]:
        """List proposals recorded in `.media-cooker/proposals.jsonl` (optionally filtered by `open`, `accepted`, `deferred`, or `rejected`)."""
        return api.proposals(_proj(project), status=status)

    @mcp.tool(annotations=_write_idem("Run pre-present quality gate"))
    def review(shot: str, present: bool = True, vision: bool | None = None,
               provider: str | None = None, model: str | None = None,
               quarantine: bool = False, agent_vision: bool | None = None,
               project: str | None = None) -> dict:
        """Run the pre-present quality gate on a shot's candidates (provenance, visual heuristics, taste memory, vision).

        When the steering agent itself is vision-capable (`agent_vision=True` or configured via `reviewer_config`),
        inspect the returned `pending_agent_vision.items` via `review_inspect` / `inspect_crop` and submit verdicts with `review_verdict`.
        """
        return _safe(
            "review",
            lambda: api.review(_proj(project), shot, present=present, vision=vision,
                               provider=provider, model=model, quarantine=quarantine,
                               caller="agent:mcp", agent_vision=agent_vision),
            shot=shot,
        )

    @mcp.tool(annotations=_ro("Inspect pending QC candidates"))
    def review_inspect(shot: str, project: str | None = None) -> dict:
        """Return the compact vision-inspection packet (`items`, `candidates` metrics, `still_checks`, `open_director_notes`) for a shot awaiting `review_verdict`."""
        return _safe("review_inspect", lambda: api.review_inspect(_proj(project), shot), shot=shot)

    @mcp.tool(annotations=_write_idem("Submit candidate QC verdicts"))
    def review_verdict(shot: str, verdicts: list[dict], model: str = "agent-mcp-vision",
                       by: str = "agent:mcp", finalize: bool = True, project: str | None = None) -> dict:
        """Submit structured vision verdicts for pending candidates.

        Supports both full pass/fail verdicts AND compact fail-closed holds:
        `[{"file": "s105", "hold": true, "defects": ["camera angle drifted; tumbler missing"]}]`.
        Passing candidates (`fit_to_show: true`) MUST come from an independent read-only Critic
        (`by="agent:critic:<id>"`, see `skill_get("cooker-critic")`) — self-review by the generating
        steering agent (`agent:mcp`) is rejected fail-closed.
        """
        try:
            return api.review_verdict(_proj(project), shot, verdicts, by=by, model=model, finalize=finalize)
        except (ValueError, LookupError, FileNotFoundError) as e:
            return {
                "status": "error",
                "error": str(e),
                "shot": shot,
                "hint": (
                    f"Call review_inspect(shot={shot!r}) and follow items[].required_schema. "
                    "Passing verdicts (fit_to_show=true) require an independent Critic subagent (by='agent:critic:<id>', see skill_get('cooker-critic')); "
                    "compact holds ({'file': ..., 'hold': true, 'defects': ['...']}) are allowed by any actor."
                ),
            }

    @mcp.tool(annotations=_write_idem("Read or toggle auto-reroll"))
    def auto_reroll(
        on: bool | None = None,
        by: str = "agent:mcp",
        project: str | None = None,
    ) -> dict:
        """Read (or director-only toggle) autonomous agent re-rolls (max 2) on review holds for boards, stills, and takes."""
        return _safe("auto_reroll", lambda: {"auto_reroll": api.auto_reroll(_proj(project), on, by=by)})

    @mcp.tool(annotations=_write_idem("Read or configure vision reviewer"))
    def reviewer_config(provider: str | None = None, model: str | None = None,
                        url: str | None = None, api_key_env: str | None = None,
                        think: bool | None = None, timeout: int | None = None,
                        agent_vision: bool | None = None, agent_model: str | None = None,
                        reset: bool = False, by: str = "agent:mcp", project: str | None = None) -> dict:
        """Read or switch the vision reviewer backend (ollama, anthropic, openai, openai_compatible, auto, or agent_vision)."""
        return _safe(
            "reviewer_config",
            lambda: api.reviewer_config(_proj(project), provider=provider, model=model, url=url,
                                        api_key_env=api_key_env, think=think, timeout=timeout,
                                        agent_vision=agent_vision, agent_model=agent_model,
                                        reset=reset, by=by),
        )

    @mcp.tool(annotations=_ro("List recent project events"))
    def events(since: int = 0, limit: int = 100, project: str | None = None) -> list[dict]:
        """Recent activity across all actors: renders, approvals, card edits, proposals, claims."""
        return api.events(_proj(project), since=since, limit=limit)

    @mcp.tool(annotations=_write_idem("Read or update song card"))
    def song(action: str = "status", track: str | None = None, by: str = "agent:mcp", project: str | None = None) -> dict:
        """Run a song card read/action (`status`, `show`, etc.) for song or music_video projects."""
        return _safe("song", lambda: api.song(_proj(project), action, track, by=by), action=action)

    return mcp


def serve(project_path=None):
    build_server(project_path).run()


run = serve
