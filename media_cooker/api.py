"""The kit's operations as plain functions returning JSON-ready data. The CLI, the MCP server and the Studio add-on all
go through here, so gates, claims and autopilot are enforced the same way for everyone.

    from media_cooker import api
    p = api.project()                      # or api.project("/path/to/production")
    api.status(p)["next"]
    api.submit(p, "stills", "3.08", ["--seeds", "1,2"], by="agent:cursor")
"""
import hashlib
import io
import json
import shutil
from pathlib import Path

from . import datasets, decisions, gates, guards, jobs, shots, songs
from .project import find
from .runtime import ClaimError, Runtime, actor_default, is_director

__all__ = ["project", "status", "shot_get", "shot_set", "media", "where", "approve", "log", "conform", "claim",
           "release", "autopilot", "reviewer", "reviewer_config", "review", "preflight", "voice_pack", "submit",
           "jobs_list", "job", "cancel", "stop", "events", "song", "ClaimError", "ConflictError"]


class ConflictError(Exception):
    """A shot card changed since it was read; re-read and try again."""


def project(path=None):
    return find(path)


def units_for(p, shot):
    units = [u for u in shots.load(p) if shot in (u.id, u.shot)]
    if not units:
        raise LookupError(f"no shot or unit {shot}")
    return units


def shot_of(p, shot):
    return units_for(p, shot)[0].shot


# reading

def _review_hold(p, shot, stage=None):
    """Latest persisted present-gate hold for this shot when reviewer is on, else None."""
    if not Runtime(p).reviewer():
        return None
    path = p.root / ".media-cooker" / "reviews" / f"{shot}.json"
    if not path.is_file():
        return None
    try:
        rep = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(rep, dict) or rep.get("may_present") is not False:
        return None
    rep_stage = rep.get("stage")
    if stage and rep_stage and rep_stage != stage:
        return None
    return rep


def status(p, shot=None):
    """Checkpoint states, claims, autopilot, active jobs and the single next action with the reason for it."""
    records = decisions.read(p)
    rt = Runtime(p)
    hook = (p.config.get("blender") or {}).get("hook")
    from . import vision
    from .harness import route
    kind = p.config.get("kind", "film")
    try:
        vcfg = vision.resolve_config(p)
    except Exception:
        vcfg = None
    out = {"project": p.name, "root": str(p.root), "hook": str(p.root / hook) if hook else None,
           "fps": p.config.get("fps", 24), "autopilot": rt.autopilot(), "reviewer": rt.reviewer(),
           "reviewer_config": ({"provider": vcfg["provider"], "model": vcfg["model"]} if vcfg else None),
           "claims": rt.claims(), "edit_sessions": rt.edit_sessions(),
           "jobs": jobs.all_jobs(rt, active_only=True), "gates": [], "units": [], "next": None,
           "harness": route(kind)}
    if datasets.root(p).is_dir():
        out["datasets"] = datasets.status(p, records)
    song_next = None
    if kind != "film" or songs.songs_dir(p).is_dir():
        out["kind"] = kind
        out["songs"] = songs.status(p, records)
        song_next = songs.next_action(out["songs"])
        if kind == "song":
            out["next"] = song_next or {"song": None, "shot": None, "unit": None, "checkpoint": "M4", "job": None,
                                        "action": "delivered" if out["songs"] else "start a song: song new <id>",
                                        "why": "every song is delivered" if out["songs"] else "no songs yet"}
            return out
    nxt = []

    def gate(c, cast=None):
        s = gates.state(p, c, cast=cast, records=records)
        out["gates"].append({"checkpoint": c, "name": gates.CHECKPOINTS[c][0], "cast": cast, "status": s.status})
        if s.status != "approved":
            nxt.append(((0, 0), {"shot": None, "unit": None, "checkpoint": c, "job": None,
                                 "action": gates.NEXT[c].format(cast=cast),
                                 "why": f"{c}{' ' + cast if cast else ''} is {s.status}"}))

    gate("C1")
    gate("C2")
    units = shots.load(p)
    for who in sorted({c for u in units for c in u.cast}):
        gate("C3", who)
    if shot:
        units = units_for(p, shot)
    for idx, u in enumerate(units, 1):
        states = gates.unit_states(p, u, records)
        out["units"].append({"id": u.id, "shot": u.shot, "scene": u.scene, "route": u.route,
                             "states": [{"checkpoint": s.checkpoint, "status": s.status, "detail": s.detail}
                                        for s in states]})
        first = next((s for s in states if s.status != "approved"), None)
        if first:
            c_idx = gates.UNIT_ORDER.index(first.checkpoint)
            preview = u.folder / "blocking" / f"{u.id}_start_preview.png"
            hold = _review_hold(p, u.shot, stage=first.checkpoint) if first.checkpoint in ("C5", "C7") else None
            if first.checkpoint == "C4":
                job_kind = "stills" if preview.is_file() else "block"
                act = (f"shot {u.shot}: board preview is on disk; approve C4 or submit stills for {u.shot}"
                       if preview.is_file() else
                       f"shot {u.shot}: submit block for {u.shot}, then ask the director to approve C4")
            elif first.checkpoint == "C5":
                job_kind = "stills"
                if hold:
                    hint = hold.get("fix_hint") or "inspect .media-cooker/reviews/" + u.shot + ".json"
                    act = (f"shot {u.shot}: HELD by present gate (may_present=false) — do not present stills; "
                           f"apply fix_hint and re-submit stills: {hint}")
                else:
                    act = f"shot {u.shot}: submit stills for {u.shot}, view shots/{u.shot}/stills/{u.shot}_stills.png, and ask the director to pick at C5"
            elif first.checkpoint == "C6":
                job_kind = "takes"
                act = f"shot {u.shot}: call book for {u.shot}, then submit takes for {u.shot}"
            else:
                job_kind = "takes"
                if hold:
                    hint = hold.get("fix_hint") or "inspect .media-cooker/reviews/" + u.shot + ".json"
                    act = (f"shot {u.shot}: HELD by present gate (may_present=false) — do not present takes; "
                           f"apply fix_hint and re-submit takes: {hint}")
                else:
                    act = f"shot {u.shot}: submit takes for {u.shot}, view the takes sheet, and ask the director to pick at C7"
            # Finish an in-progress shot (C5/C6/C7 pending) before starting a fresh C4 shot, then go in shot order
            in_progress = 0 if c_idx > 0 else 1
            entry = {
                "shot": u.shot, "unit": u.id, "checkpoint": first.checkpoint, "job": job_kind,
                "action": act,
                "why": f"{u.id} {first.checkpoint} is {first.status}{': ' + first.detail if first.detail else ''}",
            }
            if hold:
                entry["held"] = True
                entry["fix_hint"] = hold.get("fix_hint")
                entry["why"] += " (HELD by present gate)"
            nxt.append(((1, in_progress, idx, c_idx), entry))
    if nxt:
        _, out["next"] = min(nxt, key=lambda r: r[0])
    else:
        s = gates.state(p, "C8", records=records)
        action, why = ("delivery", "C8 approved") if s.status == "approved" else (gates.NEXT["C8"], "every unit is through C7")
        out["next"] = {"shot": None, "unit": None, "checkpoint": "C8", "job": None, "action": action, "why": why}
    if song_next:
        out["next"] = song_next | {"why": song_next["why"] + "; the song comes before the picture cut to it"}
    return out


def _card(p, shot):
    u = units_for(p, shot)[0]
    path = u.folder / "shot.yaml"
    return u, path


def _hash(data):
    return hashlib.sha256(data).hexdigest()[:16]


def shot_get(p, shot):
    """The shot card as data, with the hash to pass back to shot_set."""
    u, path = _card(p, shot)
    raw = path.read_bytes()
    import yaml
    return {"shot": u.shot, "path": p.rel(path), "hash": _hash(raw), "data": yaml.safe_load(raw)}


def _yaml():
    from ruamel.yaml import YAML
    y = YAML()
    y.preserve_quotes = True
    y.width = 4096
    y.indent(mapping=2, sequence=4, offset=2)
    return y


def _keep_layout(old, new):
    """ruamel re-spaces flow mappings; keep the author's text for every line whose content did not change."""
    import difflib
    import re
    a, b = old.splitlines(keepends=True), new.splitlines(keepends=True)
    norm = lambda s: "".join(s.split())
    padded = re.search(r":\s*\{ \S", old) is not None
    flow = re.compile(r"^(\s*[\w.-]+:\s*)\{(\S.*?\S)\}(\s*(#.*)?\n?)$")
    out = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, [norm(x) for x in a], [norm(x) for x in b], autojunk=False).get_opcodes():
        if op == "equal":
            out += a[i1:i2]
        else:
            out += [flow.sub(r"\1{ \2 }\3", line) if padded else line for line in b[j1:j2]]
    return "".join(out)


def _styled(value, old, indent, width=121):
    """Text with line breaks stays a literal block; long text, or text replacing a folded block, becomes a folded block
    wrapped to the card's width."""
    from ruamel.yaml.comments import CommentedMap
    from ruamel.yaml.scalarstring import FoldedScalarString, LiteralScalarString
    if isinstance(value, dict) and getattr(old, "fa", None) is not None and old.fa.flow_style():
        flow = CommentedMap(value)
        flow.fa.set_flow_style()
        return flow
    if not isinstance(value, str):
        return value
    if "\n" in value.strip():
        return LiteralScalarString(value if value.endswith("\n") else value + "\n")
    if not isinstance(old, FoldedScalarString) and len(value) <= 100:
        return value
    text = " ".join(value.split()) + "\n"
    s = FoldedScalarString(text)
    s.fold_pos, line_start, last_space = [], 0, None
    for i, ch in enumerate(text):
        if ch == " ":
            if i - line_start > width - indent and last_space is not None:
                s.fold_pos.append(last_space)
                line_start = last_space + 1
            last_space = i
    if len(text) - line_start > width - indent and last_space is not None and last_space > line_start:
        s.fold_pos.append(last_space)
    return s


def _parse_value(value):
    """YAML for structured fields. A sentence that contains a colon stays a sentence.

    safe_load turns "the dress: indigo" into a one-key mapping. That mapping then crashes the stills
    render, which expects the prompt to be text.
    """
    import yaml
    if not isinstance(value, str):
        return value
    try:
        parsed = yaml.safe_load(value)
    except yaml.YAMLError:
        return value
    if isinstance(parsed, dict) and len(parsed) == 1:
        only = next(iter(parsed))
        if isinstance(only, str) and len(only) > 40:
            return value
    return parsed


def shot_set(p, unit, key, value, by=None, expect=None):
    """Set one value in a shot card, keeping its comments and layout. key is dotted, relative to the unit
    (take.prompt, camera.lens); value is YAML text. With expect, refuse if the file changed since that hash."""
    by = by or actor_default()
    rt = Runtime(p)
    u, path = _card(p, unit)
    rt.check(by, "edit shot cards", u.shot)
    with rt.lock():
        raw = path.read_bytes()
        if expect and expect != _hash(raw):
            raise ConflictError(f"{p.rel(path)} changed since it was read (hash {_hash(raw)}, expected {expect})")
        y = _yaml()
        doc = y.load(raw)
        node = doc
        if u.id != u.shot:
            node = next((s for s in doc.get("coverage", []) if str(s["id"]) == u.id), None)
            if node is None:
                raise LookupError(f"no unit {u.id} in {p.rel(path)}")
        *parents, last = key.split(".")
        from . import metaprompts as _mp
        if last == "still_keep":
            raise ValueError("still_keep is part of the stills route and is not set from the chat")
        _recipe_hit = _mp.resolve_still_recipe(p, u, "start")
        if _recipe_hit is not None:
            _rname, _rspec = _recipe_hit
            _locked = set(_rspec.get("locked_fields") or ())
            if last in _locked or any(key.startswith(f"{lf}.") for lf in _locked):
                _msg = str(
                    _rspec.get("locked_fields_message")
                    or f"This shot uses project still recipe {_rname!r}, which locks {sorted(_locked)}."
                )
                raise ValueError(_msg)
        for k in parents:
            if node.get(k) is None:
                node[k] = {}
            node = node[k]
        parsed = _parse_value(value)
        if key in ("take.start", "take.end") and parsed is not None:
            if not isinstance(parsed, str) or not parsed.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
                raise ValueError(
                    f"{key} must be the C5-approved still image (.png), not {parsed!r}. "
                    "To approve a video take at C7, use approve/conform, not take.start.")
        old = node.get(last)
        same = old == parsed or (isinstance(old, str) and isinstance(parsed, str) and old.split() == parsed.split())
        if same:
            return {"unit": u.id, "key": key, "old": parsed, "new": parsed, "hash": _hash(raw), "changed": False}
        node[last] = _styled(parsed, old, indent=2 * (len(parents) + 2 + (u.id != u.shot)))
        buf = io.StringIO()
        y.dump(doc, buf)
        text = _keep_layout(raw.decode(), buf.getvalue()).encode()
        tmp = path.with_suffix(".yaml.tmp")
        tmp.write_bytes(text)
        tmp.replace(path)
        new_hash = _hash(text)
        if key == "camera" or key == "blocking" or key.startswith(("camera.", "blocking.")):
            dirty = p.root / ".media-cooker" / "tmp" / f"block_dirty_{u.shot}"
            dirty.parent.mkdir(parents=True, exist_ok=True)
            dirty.write_text(u.id)
    rt.emit("shot_set", by, shot=u.shot, unit=u.id, key=key)
    return {"unit": u.id, "key": key, "old": old if old is None or isinstance(old, (str, int, float, bool)) else str(old),
            "new": parsed, "hash": new_hash, "changed": True}


def _cooker_line(text):
    """The cooker output lines, including indented reasons under a gate block."""
    lines, blocks, outputs, sheet, i = text.splitlines(), [], [], "", 0
    while i < len(lines):
        ln = lines[i]
        if ln.startswith("sheet "):
            sheet = ln.strip()
        if ln.startswith(("COOKER STILL ", "COOKER TAKE ", "COOKER RENDERED ")):
            outputs.append(ln.strip().split(" ", 2)[-1])
        if ln.startswith("COOKER ") or ln.startswith("cooker:"):
            parts = [ln.strip()]
            i += 1
            while i < len(lines) and lines[i].startswith((" ", "\t")):
                if lines[i].strip():
                    parts.append(lines[i].strip())
                i += 1
            blocks.append(" ".join(parts))
            continue
        i += 1
    if outputs and (not blocks or not blocks[-1].startswith(("cooker: blocked:", "COOKER blocked", "COOKER FAILED"))):
        summary = "made: " + ", ".join(outputs)
        if sheet:
            summary += f"; {sheet}"
        return summary
    return blocks[-1] if blocks else ""


def job_outcome(p, job):
    """One line for a finished or failed render. The traceback stays in the job log."""
    res = job.get("result")
    if job.get("status") == "done" and isinstance(res, dict) and res.get("void"):
        return job_outcome(p, job | {"result": {k: v for k, v in res.items() if k != "void"}}) + " " + res["void"]
    if job.get("status") == "done" and isinstance(res, dict):
        rev = res.get("review") if isinstance(res.get("review"), dict) else None
        if rev and rev.get("may_present") is False:
            if rev.get("action") == "inspect_required":
                return (
                    "AWAITING steering-agent vision review (may_present=false): inspect candidate images at full "
                    "resolution (`cooker review <shot> --verdict <json|file>` or MCP `review_inspect` -> `review_verdict`)."
                )
            hint = rev.get("fix_hint") or "inspect the review report"
            return (f"HELD by present gate (may_present=false): do not show to the director. "
                    f"Apply fix_hint and re-run: {hint}")
        if "candidates" in res and "sheet" in res:
            if not res.get("sheet"):
                return "no presentable stills sheet was produced."
            cands = ", ".join(f"{k}: {v}" for k, v in res["candidates"].items())
            return f"sheet: {res['sheet']} (candidates {cands}). Open {res['sheet']} with view to inspect passing seeds."
        if "takes" in res and "sheet" in res:
            if not res.get("sheet"):
                return "no presentable takes sheet was produced."
            tks = ", ".join(res["takes"])
            return f"sheet: {res['sheet']} (takes: {tks}). Open {res['sheet']} with view or call review to watch them."
        if "frames" in res and "sheet" in res:
            frs = ", ".join(res["frames"])
            return f"sheet: {res['sheet']} (frames: {frs}). Open {res['sheet']} with view."
        if "made" in res:
            return "made: " + ", ".join(res["made"]) + (f". {res['note']}" if res.get("note") else "")
    detail = ""
    logf = p.root / job["log"] if job.get("log") else None
    if logf is not None and logf.is_file():
        with open(logf, errors="replace") as f:
            head = f.read(8000)
            f.seek(0, 2)
            if f.tell() > 8000:
                f.seek(max(0, f.tell() - 2000))
                tail = f.read()
            else:
                tail = ""
        text = head + "\n" + tail
        if "OutOfMemoryError" in text or "out of memory" in text.lower():
            detail = "The GPU ran out of memory. No new file was kept."
        else:
            detail = _cooker_line(text)
            if detail.startswith("cooker: blocked:") or detail.startswith("COOKER blocked"):
                detail += ". Say that checkpoint and stop. If the director already said proceed, go, or try again, submit the take. Do not ask again."
            detail = detail[:500]
            if not detail:
                errors = [ln.strip() for ln in text.splitlines()
                          if ln.strip().split(":", 1)[0].endswith("Error")]
                detail = errors[-1][:240] if errors else ""
    if not detail and job.get("exit") not in (0, None):
        detail = f"exit {job.get('exit')}"
    if not detail and job.get("status") == "done":
        detail = "finished"
    return detail


def _guide(stills, takes, held, sheets, c5_open):
    """Which file to open, and which files exist but did not make the cut."""
    approved = [s for s in stills if s.get("approved")]
    on_sheet = {s["path"] for s in stills if s.get("n")}
    if approved and not c5_open:
        look = {"path": approved[-1]["path"],
                "why": "This still is the approved one. Open it with view. aside did not make the cut."}
    elif sheets.get("stills"):
        look = {"path": sheets["stills"],
                "why": "Open this contact sheet with view. It is the current set of stills. aside are files that are not on it."}
    elif stills:
        look = {"path": stills[-1]["path"], "why": "Newest still in the shot folder. Open it with view."}
    else:
        look = None
    aside = []
    for s in stills:
        if s.get("approved"):
            continue
        if c5_open and s["path"] in on_sheet:
            continue
        note = "not the approved still" if not c5_open else "in the folder, not on the current sheet"
        aside.append({"path": s["path"], "note": note})
    for path in held:
        aside.append({"path": path, "note": "set aside in _hold"})
    for t in takes:
        if t.get("approved"):
            continue
        aside.append({"path": t["path"], "note": "take, not in the cut. review the unit to watch it."})
    cut = next((t["path"] for t in takes if t.get("approved")), None)
    return look, aside, cut


def _digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def comfy_saved(p, shot, project_files):
    """Files ComfyUI wrote for this shot. Cooker copies one result per seed and renames it, so the output folder
    keeps names the shot folder does not use, and anything that was not copied never reaches the contact sheet."""
    root = Path(str((p.config.get("comfy") or {}).get("root") or "")).expanduser()
    out = root / "output"
    if not root or not out.is_dir():
        return []
    known = {}
    for rel in project_files:
        f = (p.root / rel).resolve()
        if f.is_file() and (p.root.resolve() == f or p.root.resolve() in f.parents):
            known.setdefault(_digest(f), rel)
    rows = []
    out_r = out.resolve()
    found = []
    for pattern in (f"{shot}_*", f"{shot}.*"):
        found.extend(out.rglob(pattern))
    for f in sorted(set(found)):
        if not f.is_file() or f.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp", ".mp4"}:
            continue
        try:
            f.resolve().relative_to(out_r)
        except ValueError:
            continue
        same = known.get(_digest(f))
        rows.append({
            "path": str(f.resolve().relative_to(root.resolve())),
            "same_as": same,
            "note": (f"Already in the shot as {same}." if same
                     else "Saved by ComfyUI and not copied into the shot, so it was not presented."),
        })
    return rows


def where(p, target):
    """Paths to open when working a shot/take by hand (Blender, ComfyUI, files). See handoff.where."""
    from . import handoff
    return handoff.where(p, target)


def media(p, shot):
    """What a shot has made so far, for review: board frames, still candidates (numbered as on the sheet) and takes,
    each marked approved if the unit's current C5 or C7 approval lists it."""
    units = units_for(p, shot)
    records = decisions.read(p)
    folder = units[0].folder
    index = {}
    sheet_index = folder / "stills" / f"{units[0].shot}_stills.json"
    if sheet_index.is_file():
        import json
        index = {path: int(n) for n, path in json.loads(sheet_index.read_text()).items()}
    out = {"shot": units[0].shot, "units": [u.id for u in units], "board": [], "stills": [], "takes": [],
           "sheets": {k: p.rel(v) for k, v in (("board", folder / "board" / f"{units[0].shot}_board.png"),
                                                 ("stills", folder / "stills" / f"{units[0].shot}_stills.png"))
                      if v.is_file()}}
    for u in units:
        approved = {}
        for c in ("C5", "C7"):
            s = gates.state(p, c, u, records=records)
            if s.record and s.status in ("approved", "changed"):
                approved[c] = {f for f in s.record.get("files", {}) if u.owns(f)}
        for f in sorted((folder / "blocking").glob(f"{u.id}_*_preview.png")):
            out["board"].append({"unit": u.id, "state": f.stem[len(u.id) + 1:-len("_preview")], "path": p.rel(f)})
        for f in sorted((folder / "stills").glob(f"{u.id}_*_s*.png"), key=lambda f: f.stat().st_mtime):
            state, _, seed = f.stem[len(u.id) + 1:].rpartition("_s")
            if not seed.isdigit():
                continue
            rel = p.rel(f)
            out["stills"].append({"unit": u.id, "state": state, "seed": int(seed), "n": index.get(rel), "path": rel,
                                  "approved": rel in approved.get("C5", ())})
        for f in sorted((folder / "takes").glob(f"{u.id}_*.mp4"), key=lambda f: f.stat().st_mtime):
            rel = p.rel(f)
            out["takes"].append({"unit": u.id, "name": f.stem[len(u.id) + 1:], "path": rel,
                                 "approved": rel in approved.get("C7", ())})
    held = []
    hold = folder / "stills" / "_hold"
    if hold.is_dir():
        for u in units:
            held += [p.rel(f) for f in sorted(hold.glob(f"{u.id}_*.png"), key=lambda f: f.stat().st_mtime)]
    quarantined = []
    for sub, pat in (("stills", "*.png"), ("takes", "*.mp4")):
        qdir = folder / sub / "_failed_gate"
        if qdir.is_dir():
            for u in units:
                quarantined += [p.rel(f) for f in sorted(qdir.glob(f"{u.id}_{pat}"), key=lambda f: f.stat().st_mtime)]
    c5_open = any(
        {s.checkpoint: s.status for s in gates.unit_states(p, u, records=records)}.get("C5") != "approved"
        for u in units
    )
    look, aside, cut = _guide(out["stills"], out["takes"], held, out["sheets"], c5_open)
    for path in quarantined:
        aside.append({"path": path, "note": "quarantined in _failed_gate (failed present gate)"})
    rev_hold = _review_hold(p, out["shot"], stage="C5" if c5_open else "C7")
    if rev_hold:
        look = None
        out["review_hold"] = {
            "may_present": False,
            "fix_hint": rev_hold.get("fix_hint"),
            "report": f".media-cooker/reviews/{out['shot']}.json",
        }
    out["look"] = look
    out["cut"] = cut
    out["aside"] = aside
    project_files = ([b["path"] for b in out["board"]] + [s["path"] for s in out["stills"]]
                     + [t["path"] for t in out["takes"]] + list(out["sheets"].values()))
    edit = folder / "edit" / f"{units[0].id}.mp4"
    if edit.is_file():
        project_files.append(p.rel(edit))
    out["comfy"] = comfy_saved(p, units[0].shot, project_files)
    mine = [j for j in jobs.all_jobs(Runtime(p)) if j.get("shot") == out["shot"] or j.get("target") == out["shot"]]
    out["jobs"] = [{"id": j["id"], "kind": j["kind"], "status": j["status"],
                    "finished": j.get("finished"), "outcome": job_outcome(p, j)} for j in mine[-4:][::-1]]
    # Lineage hint (BMT): polish lives beside takes, cut reads edit/
    from .handoff import polish_dir
    out["lineage"] = [{"unit": u.id, "takes": p.rel(u.folder / "takes"), "polish": p.rel(polish_dir(u)),
                       "edit": p.rel(u.folder / "edit" / f"{u.id}.mp4"),
                       "rule": "source takes/ → optional polish/ → conform edit/; never overwrite takes/ with polish"}
                      for u in units]
    from . import workspace
    out["files"] = workspace.stage_files(p, out["shot"])
    out["workflows"] = {
        u.id: {k: workspace.workflow_status(p, u, k) for k in ("still", "take")}
        for u in units
    }
    out["comfy_url"] = (p.config.get("comfy") or {}).get("url", "http://127.0.0.1:8188")
    out["where"] = f"cooker where {out['shot']}"
    return out


def files(p, shot, stage=None):
    """Editable source and artifact files for a shot, grouped by stage (C4, C5, C6, C7, project)."""
    from . import workspace
    return workspace.stage_files(p, shot, stage=stage)


def workflow(p, shot, kind="still", *, enable=None, overwrite=False, unit_id=None):
    """Export and/or toggle a director-editable ComfyUI workflow JSON for a shot's unit."""
    from . import workspace
    units = units_for(p, unit_id or shot)
    results = [workspace.export_workflow(p, u, kind, enable=enable, overwrite=overwrite) for u in units]
    return results[0] if len(results) == 1 else results


def resume(p, shot, *, by="director", release=True, dirty_board=False):
    """Re-sync pipeline state after manual edits in Blender, ComfyUI, or an external editor."""
    from . import workspace
    return workspace.resume(p, shot, by=by, release_claim=release, dirty_board=dirty_board)


def log(p, n=20):
    return [{k: v for k, v in r.items() if k != "_line"} for r in decisions.read(p)[-n:]]


# decisions

def approve(p, checkpoint, scope, note, files=(), verdict="approved", by=None):
    """Record a decision. Approvals and rejections are always the director's: an agent passes the director's words
    verbatim and is recorded as 'director (via <agent>)'. An agent's own remarks are notes."""
    by = by or actor_default()
    gates.check_scope(checkpoint, scope)
    if checkpoint in gates.FILE_CHECKPOINTS and verdict == "approved" and not files:
        raise gates.GateError(f"{checkpoint} approves files: pass each approved file")
    if checkpoint == "C4" and verdict == "approved" and not files and scope.startswith("shot:"):
        try:
            units = units_for(p, scope.split(":", 1)[1])
            auto = [
                p.rel(f)
                for u in units
                for f in sorted((u.folder / "blocking").glob(f"{u.id}_*_preview.png"))
                if f.is_file()
            ]
            if auto:
                files = auto
        except LookupError:
            pass
    who = by if is_director(by) or verdict == "note" else f"director (via {by})"
    extra = None
    if checkpoint in ("C3", "D1") and verdict != "note":
        cast = scope.split(":", 1)[1] if checkpoint == "C3" else \
            datasets.config(p, scope.split(":", 1)[1].split("/")[0]).get("cast")
        version = decisions.canon(p, cast) if cast else None
        extra = {"canon": version} if version else None
    rec = decisions.append(p, checkpoint, scope, verdict, note, files, who, extra)
    if checkpoint == "D1" and verdict == "rejected":
        datasets.reject_moves(p, scope, rec["files"])
    if verdict == "rejected" and checkpoint in ("C5", "C7") and files:
        moved_stills = False
        for rel in rec.get("files", {}):
            src = p.root / rel
            if src.is_file() and src.parent.name in ("stills", "takes"):
                hold = src.parent / "_hold"
                hold.mkdir(parents=True, exist_ok=True)
                src.replace(hold / src.name)
                if src.parent.name == "stills":
                    moved_stills = True
        if moved_stills and scope.startswith("shot:"):
            try:
                from . import stills as stills_mod
                stills_mod.run(p, units_for(p, scope.split(":", 1)[1]), [], sheet_only=True)
            except Exception:
                pass
    Runtime(p).emit("decision", who, checkpoint=checkpoint, scope=scope, verdict=verdict, files=list(rec["files"]))
    return rec


def conform(p, shot, by=None):
    """Copy each unit's C7-approved take to its fixed edit path, shots/<id>/edit/<unit>.mp4, which the Blender edit
    points at; re-conforming after a new approval updates the cut without touching its cuts or in/out points."""
    by = by or actor_default()
    units = units_for(p, shot)
    rt = Runtime(p)
    rt.check(by, "conform", units[0].shot)
    out = []
    for u in units:
        s = gates.state(p, "C7", u)
        if s.status != "approved":
            out.append({"unit": u.id, "take": None, "edit": None, "status": s.status})
            continue
        take = next(f for f in s.record["files"] if u.owns(f))
        dst = u.folder / "edit" / f"{u.id}.mp4"
        dst.parent.mkdir(exist_ok=True)
        shutil.copy2(p.root / take, dst)
        out.append({"unit": u.id, "take": take, "edit": p.rel(dst), "status": "conformed"})
    rt.emit("conform", by, shot=units[0].shot, units=[o["unit"] for o in out if o["edit"]])
    return out


# coordination

def claim(p, shot, by=None, note=None):
    return Runtime(p).claim(shot_of(p, shot), by or actor_default(), note=note)


def release(p, shot, by=None):
    return Runtime(p).release(shot_of(p, shot), by or actor_default())


def autopilot(p, on=None, by=None):
    rt = Runtime(p)
    return rt.autopilot() if on is None else rt.set_autopilot(on, by or actor_default())


def reviewer(p, on=None, by=None):
    """Show or set the independent objective reviewer (default on). Director-only to toggle. Never approves takes."""
    rt = Runtime(p)
    return rt.reviewer() if on is None else rt.set_reviewer(on, by or actor_default())


def reviewer_config(p, *, provider=None, model=None, url=None, api_key_env=None, think=None, timeout=None,
                    agent_vision=None, agent_model=None, api=None, local=None,
                    reset=False, by=None):
    """Show or configure the vision reviewer routing (auto | agent | ollama | openai | anthropic | gemini).
    Both the director and AI agents (while autopilot is on) may set provider/model and fallback tiers."""
    from . import vision
    rt = Runtime(p)
    updates = {
        k: v for k, v in (
            ("provider", provider),
            ("model", model),
            ("url", url),
            ("api_key_env", api_key_env),
            ("think", think),
            ("timeout", timeout),
            ("agent_vision", agent_vision),
            ("agent_model", agent_model),
            ("api", api),
            ("local", local),
        ) if v is not None
    }
    if updates or reset:
        if "provider" in updates:
            prov = str(updates["provider"]).strip().lower()
            if prov not in vision.PROVIDERS:
                raise ValueError(f"unknown reviewer provider {prov!r}; choose from {', '.join(vision.PROVIDERS)}")
            updates["provider"] = prov
        if isinstance(updates.get("api"), dict) and updates["api"].get("provider"):
            ap = str(updates["api"]["provider"]).strip().lower()
            if ap not in vision.API_PROVIDERS:
                raise ValueError(f"unknown reviewer api provider {ap!r}; choose from {', '.join(vision.API_PROVIDERS)}")
            updates["api"] = {**updates["api"], "provider": ap}
        rt.set_reviewer_config(updates, by or actor_default(), reset=bool(reset))
    routing = vision.describe_routing(p, caller=by)
    return {"reviewer": rt.reviewer(), "active": routing["active"], "routing": routing, "override": rt.reviewer_config()}


def review(p, shot, present=False, vision=None, *, provider=None, model=None, quarantine=False,
           caller=None, agent_vision=None):
    """Run objective checks for a shot. Never writes approved/rejected.

    present=True: fail-closed pre-present gate (provenance + heuristics + vision); see may_present / fix_hint.
    """
    from . import review as review_mod
    return review_mod.run(p, shot, present=bool(present), vision=vision,
                          provider=provider, model=model, quarantine=bool(quarantine),
                          caller=caller, agent_vision=agent_vision)


def review_verdict(p, shot, payload, *, by=None, model=None, finalize=True):
    """Submit a steering vision-capable agent's structured verdict(s) for pending candidates."""
    from . import review as review_mod
    return review_mod.submit_verdict(p, shot, payload, by=by or actor_default(), model=model, finalize=finalize)


def preflight(p, shot):
    """Pre-flight audit of a shot's exact staged pictures, assembled prompt, structural risks, and open director flags."""
    from . import preflight as preflight_mod
    return preflight_mod.check(p, shot)


def voice_pack(p, cast_name, out=None):
    """Copy a cast member's voice refs into a reusable kit folder."""
    from . import voice
    return voice.pack(p, cast_name, out=out)


def seed_list(value):
    """Integers from '2,3', '2, 3', '[2, 3]' or a list. The worker splits on commas and calls int()."""
    if value is None or value == "":
        return None
    if isinstance(value, (list, tuple)):
        parts = [str(v) for v in value]
    else:
        parts = str(value).strip().strip("[]()").replace(" ", "").split(",")
    try:
        nums = [int(p) for p in parts if p != ""]
    except ValueError:
        raise ValueError("seeds must be comma-separated integers, for example 2,3") from None
    if not nums:
        raise ValueError("seeds must be comma-separated integers, for example 2,3")
    return nums


def gate_for_job(p, kind, shot):
    """Raise GateError before a job is queued, with the same reason the worker would stop on."""
    need = {"stills": "C4", "takes": "C6"}.get(kind)
    if kind not in ("block", "stills", "takes"):
        raise ValueError(f"job kind must be one of block, stills, takes")
    units = units_for(p, shot)
    if need:
        for u in units:
            gates.require(p, u, need)
            if kind == "takes":
                gates.verify_take_inputs(p, u)


def submit(p, kind, shot, args=(), by=None, chat=None):
    """Queue a GPU or headless Blender job for a shot or unit; the worker runs `cooker <kind> <shot> <args>`."""
    gate_for_job(p, kind, shot)
    args = list(args)
    seeds = seed_list(args[args.index("--seeds") + 1]) if "--seeds" in args[:-1] else None
    if "--sheet-only" not in args:
        guards.rounds(p, units_for(p, shot), kind, seeds)
    return jobs.submit(Runtime(p), kind, shot, args, by or actor_default(), shot=shot_of(p, shot), chat=chat)


def song(p, action, song_id=None, by=None, **opts):
    """A song action (songs.ACTIONS). Actions that use the GPU or a headless Blender are checked against their
    gates, then queued as a job; the rest run here. Agents need autopilot on, like any other change."""
    by = by or actor_default()
    if action not in songs.ACTIONS:
        raise ValueError(f"unknown song action {action}; one of {', '.join(songs.ACTIONS)}")
    if action not in songs.READ_ONLY:
        Runtime(p).check(by, f"song {action}", song_id)
    if not songs.ACTIONS[action][0]:
        result = songs.run(p, action, song_id, by, **opts)
        if action not in songs.READ_ONLY:
            Runtime(p).emit("song", by, song=song_id, action=action, made=(result or {}).get("made", []))
        return result
    songs.run(p, action, song_id, by, dry=True, **opts)
    return jobs.submit(Runtime(p), "song", songs.get(p, song_id).id, [action, *songs.to_args(action, opts)], by)


def dataset(p, action, name, by=None, **opts):
    """A dataset action (datasets.ACTIONS). Screening is the director's, at D1 through approve."""
    by = by or actor_default()
    if action not in datasets.ACTIONS:
        raise ValueError(f"unknown dataset action {action}; one of {', '.join(datasets.ACTIONS)}")
    if action not in datasets.READ_ONLY:
        Runtime(p).check(by, f"dataset {action}", name)
    result = datasets.run(p, action, name, **opts)
    if action not in datasets.READ_ONLY:
        Runtime(p).emit("dataset", by, dataset=name, action=action, made=(result or {}).get("made", []))
    return result


def fx(p, effect, unit, by=None, **opts):
    """A beat effect on one unit: glow (on its approved take) or warp (reference footage to the beat)."""
    from . import beats
    by = by or actor_default()
    if effect not in ("glow", "warp"):
        raise ValueError("fx is glow or warp")
    u = next((x for x in shots.load(p) if x.id == unit), None)
    if u is None:
        raise ValueError(f"no unit {unit}")
    Runtime(p).check(by, f"fx {effect}", u.shot)
    result = getattr(beats, effect)(p, u, **{k: v for k, v in opts.items() if v is not None})
    Runtime(p).emit("fx", by, shot=u.shot, unit=u.id, effect=effect, made=result["made"])
    return result


def jobs_list(p, active_only=False):
    return jobs.all_jobs(Runtime(p), active_only)


def job(p, job_id):
    return jobs.get(Runtime(p), job_id)


def cancel(p, job_id, by=None):
    return jobs.cancel(Runtime(p), job_id, by or actor_default())


def stop(p, by=None):
    cancelled, lines = jobs.stop_all(Runtime(p), by or actor_default())
    return {"cancelled": cancelled, "stopped": lines}


def events(p, since=0):
    return Runtime(p).events(since)
