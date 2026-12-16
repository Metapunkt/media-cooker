"""A chat with a local Ollama model that drives the kit.

Ollama keeps nothing between requests. Each session is a jsonl thread under `.media-cooker/chat/`, and every turn sends
that thread back, so context accumulates in the project. Tool calls go through the same API as the CLI. Changes to
the open Blender scene are returned as actions; the Studio add-on applies them.
"""
import base64
import io
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib import error, request

from PIL import Image

from . import api, compat
from .harness import route

DIR = Path(".media-cooker") / "chat"
ROUNDS = 6
TEXT_CAP = 3200
WIRE_CHAR_BUDGET = 9000
IMAGE_MAX = 1280

SYSTEM = """You are the assistant in Cooker Studio, inside Blender, for this film project.
Drive the film through the tools. status tells you the single next action.
shot_set writes the shot card. submit queues a board, stills, or takes job.
show_camera places that unit's camera in the open scene and looks through it.
view opens an image from the project in the Image Editor. Pass a project-relative path.
review lays that unit's takes on the Sequencer as muted strips.
scene lists the open scene. Call it before you rename nothing: you may only move, hide, recolor,
or reassign objects and materials that scene lists, by their exact names.
move_object sets location in metres and, if given, rotation in degrees and scale.
hide_object hides or shows an object in the viewport and the render. hide false shows it. There is no show_object tool.
set_material changes a material's color (three numbers from 0 to 1), roughness, or metallic.
assign_material puts an existing material on an existing object.
Use the director's words only. Never approve or reject a checkpoint on your own.
If the director says proceed, go, try again, or yes, call submit. Cooker records that message. Do not ask permission again.
After a scene change, say which object or material you changed.
status.next is information. Queue a job only when the user's message asks for that work.
shot_set expect is the hash from shot_get, the short hex string, not the card.
Saying you will update the shot card or queue a job does nothing. Call shot_set or submit.
Project-specific still recipes (if declared in `<project>/metaprompts/stills.yaml`) run automatically when opted in; do not override recipe-locked fields unless asked. Before presenting or re-running any shot, ALWAYS open every candidate at full resolution with view and inspect the whole frame (board match, open director notes, anatomy, hands, wrists, limbs, hips, faces, props, lighting/seams, artefacts) — never wave a still through just because the automated gate passed. After a held run, classify the root cause (visual input/board vs route/params vs wording) and test 1 seed before running a 4-seed sheet."""


def _latest_user(rows):
    """The director's latest line. A [cooker] line is a finished job, not the director."""
    for r in reversed(rows):
        if r.get("kind") == "message" and r.get("role") == "user" and not str(r.get("content") or "").startswith("[cooker]"):
            return (r.get("content") or "").strip()
    return ""


def _go_ahead(text):
    """The director already told the chat to proceed. Their words are the approval; do not ask again."""
    t = " ".join((text or "").split())
    if not t or "?" in t:
        return False
    if re.fullmatch(r"(go|proceed|try again|yes|do it|go ahead|render it|render the take|run it|run the take|just do it|stop asking|(render|run|do|generate|start)\s+(the\s+)?next\s+(shot|unit|one)|next\s+shot)[.!]*", t, re.I):
        return True
    return (len(t) <= 96 and re.search(r"\b(proceed|go ahead|try again|render the next shot|do the next shot|run the next shot|generate stills|run takes)\b", t, re.I)
            and not re.search(r"\b(change|set|make|use|don't|do not|wrong|instead)\b", t, re.I))


def _asks(text):
    return bool(re.search(r"(\bgo\?|\bshall i\b|\bshould i\b|\bdo you want\b|\bwant me to\b|\bpermission to\b)", text or "", re.I))


def _record_go(p, rows, kind, shot, by):
    """Record C4 (for stills when the board preview is on disk) or C6 (for takes) with the director's own go-ahead."""
    from .runtime import is_director
    if not is_director(by) or not _go_ahead(_latest_user(rows)):
        return False
    units = api.units_for(p, shot)
    if kind == "stills":
        from . import gates
        if all(gates.unit_states(p, u)[0].status == "approved" for u in units):
            return False
        files = [str(units[0].rel_folder / "shot.yaml")]
        for u in units:
            prev = u.folder / "blocking" / f"{u.id}_start_preview.png"
            if not prev.is_file():
                return False
            files.append(p.rel(prev))
        api.approve(p, "C4", f"shot:{units[0].shot}", _latest_user(rows), files, "approved", by)
        return True
    if kind != "takes":
        return False
    from . import book as book_mod
    path = book_mod.write(p, units)
    api.approve(p, "C6", f"shot:{units[0].shot}", _latest_user(rows),
                [p.rel(path), str(units[0].rel_folder / "shot.yaml")], "approved", by)
    return True


def _infer_recent_shot(rows, fallback=None):
    for r in reversed(rows):
        txt = str(r.get("content") or "")
        m = re.findall(r"\b(\d+\.\d+)\b", txt)
        if m:
            return m[-1]
        for img in (r.get("images") or []):
            m2 = re.search(r"\b(\d+\.\d+)\b", str(img))
            if m2:
                return m2.group(1)
    return fallback


def _record_director_approval(p, text, rows, shot, by):
    """When the director explicitly approves a candidate (e.g. 's3 approved. proceed with next shot'),
    record the decision verbatim in decisions.log and run conform/book deterministically."""
    from .runtime import is_director
    t = " ".join((text or "").split())
    if not is_director(by) or not t or "?" in t:
        return None
    if not re.search(r"\bapprov(?:e|ed)\b", t, re.I) or re.search(r"\b(not|don't|do not|never|unapproved|reject)\b", t, re.I):
        return None
    explicit_shots = re.findall(r"\b(\d+\.\d+)\b", t)
    target = explicit_shots[-1] if explicit_shots else _infer_recent_shot(rows[:-1], shot)
    if not target:
        return None
    try:
        units = api.units_for(p, target)
    except Exception:
        return None
    u = units[0]
    from . import book as book_mod, gates
    states = {s.checkpoint: s.status for s in gates.unit_states(p, u)}
    m_seed = re.search(r"\b(?:s|seed\s*|takes?\s*|stills?\s*|#)(\d+)\b", t, re.I)
    seed_n = int(m_seed.group(1)) if m_seed else None
    wants_take = bool(re.search(r"\btakes?\b", t, re.I)) or (states.get("C5") == "approved" and states.get("C7") != "approved")
    if wants_take and seed_n is not None:
        # Ensure take.start was not corrupted with an .mp4
        c5 = gates.state(p, "C5", u)
        if c5.record and c5.record.get("files"):
            c5_still = next((f for f in c5.record["files"] if u.owns(f)), None)
            cur_start = (u.data.get("take") or {}).get("start")
            if c5_still and cur_start != c5_still:
                api.shot_set(p, u.id, "take.start", c5_still, by)
                u = api.units_for(p, target)[0]
        if gates.state(p, "C6", u).status != "approved":
            pb = book_mod.write(p, [u])
            api.approve(p, "C6", f"shot:{u.shot}", t, [p.rel(pb), str(u.rel_folder / "shot.yaml")], "approved", by)
        tdir = u.folder / "takes"
        cand = None
        for prefix in (f"{u.id}_s{seed_n}.mp4", f"{u.id}_g{seed_n}.mp4"):
            if (tdir / prefix).is_file():
                cand = p.rel(tdir / prefix)
                break
        if cand:
            api.approve(p, "C7", f"shot:{u.shot}", t, [cand], "approved", by)
            api.conform(p, u.shot, by)
            return f"[cooker] Approved C7 for {u.shot} ({cand}) and conformed shots/{u.shot}/edit/{u.id}.mp4."
    if not wants_take and seed_n is not None:
        if gates.unit_states(p, u)[0].status != "approved":
            prev = u.folder / "blocking" / f"{u.id}_start_preview.png"
            c4_files = [str(u.rel_folder / "shot.yaml")] + ([p.rel(prev)] if prev.is_file() else [])
            api.approve(p, "C4", f"shot:{u.shot}", t, c4_files, "approved", by)
        sdir = u.folder / "stills"
        cand = None
        idx_file = sdir / f"{u.shot}_stills.json"
        if idx_file.is_file():
            idx = json.loads(idx_file.read_text(encoding="utf-8"))
            if str(seed_n) in idx and (p.root / idx[str(seed_n)]).is_file():
                cand = idx[str(seed_n)]
        if not cand and (sdir / f"{u.id}_start_s{seed_n}.png").is_file():
            cand = p.rel(sdir / f"{u.id}_start_s{seed_n}.png")
        if cand:
            api.approve(p, "C5", f"shot:{u.shot}", t, [cand], "approved", by)
            api.shot_set(p, u.id, "take.start", cand, by)
            return f"[cooker] Approved C5 for {u.shot} ({cand}) and set take.start to {cand}."
    return None


def _will_act(text):
    """The model wrote that it will edit the card or queue a job, and did not call the tool."""
    t = text or ""
    if re.search(r"would you like|shall i|do you want", t, re.I):
        return False
    return bool(re.search(
        r"\b(i will|i'll|i am|i'm)\b[\s\S]{0,160}\b(submit|submitting|resubmit|update the shot card|rewrite the prompt|write the prompt book|call book)\b",
        t, re.I))


def _dir(p):
    d = p.root / DIR
    d.mkdir(parents=True, exist_ok=True)
    return d


def _now():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _path(p, session):
    f = (_dir(p) / f"{session}.jsonl").resolve()
    if _dir(p).resolve() not in f.parents:
        raise ValueError(f"no session {session}")
    return f


def _read(p, session):
    f = _path(p, session)
    if not f.is_file():
        raise LookupError(f"no chat session {session}")
    rows = [json.loads(line) for line in f.read_text(encoding="utf-8").splitlines() if line.strip()]
    if not rows or rows[0].get("kind") != "session":
        raise ValueError(f"{session} is not a chat session")
    return f, rows


def _write(f, rows):
    text = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    tmp = f.with_suffix(".jsonl.tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    compat.replace(tmp, f)


def _live(p, session):
    """The session a turn is writing, so the Studio panel can show the stack while the model is still working."""
    f = _dir(p) / "live.json"
    if session:
        f.write_text(json.dumps({"session": session}), encoding="utf-8", newline="\n")
    else:
        f.unlink(missing_ok=True)


def sessions(p):
    out = []
    for f in sorted(_dir(p).glob("*.jsonl")):
        first = f.read_text(encoding="utf-8").splitlines()
        if not first:
            continue
        head = json.loads(first[0])
        if head.get("kind") != "session":
            continue
        out.append({"id": head["id"], "started": head["started"], "title": head.get("title") or head["id"],
                     "messages": sum(1 for line in first[1:] if json.loads(line).get("kind") == "message")})
    return out


def new_session(p, title=None, from_session=None):
    sid = datetime.now().strftime("%Y%m%d-%H%M%S")
    rows = [{"kind": "session", "id": sid, "started": _now(), "title": title or sid}]
    if from_session:
        _, old = _read(p, from_session)
        rows.extend(r for r in old if r.get("kind") == "message")
        rows[0]["from"] = from_session
    _write(_path(p, sid), rows)
    return {"id": sid, "title": rows[0]["title"], "path": str(_path(p, sid)), "messages": len(rows) - 1}


def show(p, session):
    _, rows = _read(p, session)
    return {"id": session, "title": rows[0].get("title") or session,
            "messages": [r for r in rows if r.get("kind") == "message"]}


def rename(p, session, title):
    """The file name stays the session id. The title is the name shown in the thread menu."""
    title = (title or "").strip()
    if not title:
        raise ValueError("a thread needs a name")
    f, rows = _read(p, session)
    rows[0]["title"] = title
    _write(f, rows)
    return {"id": session, "title": title}


def _ollama(p):
    cfg = p.config.get("ollama") or {}
    return str(cfg.get("url") or "http://127.0.0.1:11434").rstrip("/"), cfg.get("model") or ""


def models(p):
    """Models installed in the Ollama server this project talks to."""
    url, _ = _ollama(p)
    req = request.Request(url + "/api/tags")
    try:
        with request.urlopen(req, timeout=10) as res:
            data = json.loads(res.read().decode())
    except error.URLError as e:
        raise RuntimeError(f"Ollama at {url} did not answer ({e.reason})") from e
    return [{"name": m["name"], "size": m.get("size") or 0} for m in data.get("models") or []]


def _watch(p, rel):
    """A project file, or a file ComfyUI saved under its output folder."""
    rel = str(rel).lstrip("/")
    root = p.root.resolve()
    f = (root / rel).resolve()
    if f.is_file() and (root == f or root in f.parents):
        return f
    comfy = Path(str((p.config.get("comfy") or {}).get("root") or "")).expanduser()
    if comfy:
        comfy = comfy.resolve()
        c = (comfy / rel).resolve()
        out = (comfy / "output").resolve()
        if c.is_file() and (out == c or out in c.parents):
            return c
    raise FileNotFoundError(f"no image {rel}")


def _image(p, rel):
    f = _watch(p, rel)
    im = Image.open(f).convert("RGB")
    im.thumbnail((IMAGE_MAX, IMAGE_MAX))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode()


def _clip(text):
    text = text if isinstance(text, str) else json.dumps(text, ensure_ascii=False, default=str)
    return text if len(text) <= TEXT_CAP else text[:TEXT_CAP] + "…"


def _locks(p, rows, shot):
    """Approvals and the director's notes, so the model is told what is already decided."""
    from . import decisions, gates, shots
    latest = ""
    for r in reversed(rows):
        if r.get("kind") == "message" and r.get("role") == "user" and not str(r.get("content") or "").startswith("[cooker]"):
            latest = r.get("content") or ""
            break
    mentioned = set(re.findall(r"\b\d+\.\d+\b", latest))
    if shot:
        mentioned.add(str(shot))
    records = decisions.read(p)
    approved, open_work = [], []
    for u in shots.load(p):
        states = gates.unit_states(p, u, records)
        done = [s.checkpoint for s in states if s.status == "approved"]
        waiting = [f"{s.checkpoint} {s.status}" for s in states if s.status != "approved"]
        if done and not waiting:
            approved.append(u.id)
        elif done:
            open_work.append(f"{u.id} ({done[-1]} ok, next {waiting[0]})")
        elif waiting:
            open_work.append(f"{u.id} ({waiting[0]})")
    notes = [r for r in records if r.get("verdict") == "note"]
    if mentioned:
        picked = [r for r in notes if any(m in (r.get("scope") or "") for m in mentioned) or r.get("scope") == "project"][-8:]
    else:
        picked = notes[-6:]
    lines = [
        "Locked decisions. An approved checkpoint stays approved. Do not queue a board, stills, or takes for an approved shot unless the director's latest message asks to redo that shot.",
        "A note is the director's words. It wins over status.next and over your own plan.",
        "status.next is the film-wide gate. It is not an order to ignore the shot the director named.",
        "media.look is the picture to open with view before you judge a shot. media.aside are files that did not make the cut. media.comfy is every file ComfyUI saved for the shot. same_as means it was copied into the project under that name. A comfy file with no same_as was never presented: open it with view and show it to the director. media.jobs are renders, including ones that saved nothing. The decision log does not list those.",
        "A line that starts with [cooker] is a finished job reporting back. It is not the director. Say what happened. Do not queue another job because a render finished. A job that failed before it rendered can be corrected and submitted once.",
    ]
    if approved:
        lines.append("Approved through C7: " + ", ".join(approved))
    if open_work:
        lines.append("Outstanding: " + "; ".join(open_work))
    if picked:
        lines.append("Director notes:")
        for r in picked:
            note = " ".join((r.get("note") or "").split())
            if len(note) > 400:
                note = note[:400] + "…"
            lines.append(f"- {r.get('scope')} {r.get('checkpoint')}: {note}")
    return "\n".join(lines)


def _dedup_lines(text):
    """Collapse runaway repeated lines so a model loop cannot bloat the stored thread or context."""
    lines, out, seen_recent = (text or "").splitlines(), [], []
    for ln in lines:
        s = ln.strip()
        if s and seen_recent.count(s) >= 2:
            continue
        out.append(ln)
        if s:
            seen_recent.append(s)
            if len(seen_recent) > 8:
                seen_recent.pop(0)
    return "\n".join(out).strip()


def _wire(p, rows, shot=None):
    """Messages for Ollama. Image paths stored in the thread are attached here, not written into the file as pixels.

    A selected shot is context for this request. It is not written into the user's line, so a message that names
    another shot stays that message.
    """
    latest = _latest_user(rows)
    nxt = (api.status(p).get("next") or {})
    if re.search(r"\bnext\s+(shot|unit|one)\b", latest, re.I) and nxt.get("shot"):
        shot = nxt["shot"]
    system = SYSTEM + "\n\n" + route() + "\n" + _locks(p, rows, shot)
    if nxt.get("shot"):
        system += (f"\nNext unfinished shot in the pipeline: {nxt['shot']} at {nxt.get('checkpoint')} "
                   f"(next job: {nxt.get('job')}; {nxt.get('action')}). "
                   "If the director says 'render the next shot' or 'next shot', work on this shot.")
    if shot:
        system += (f"\nThe shot menu has {shot} selected. That is not part of the user's message. "
                   "When the user names a shot or asks for the next shot, work on that shot. Use the menu only when the message names none.")
    out = [{"role": "system", "content": system}]
    msg_rows = [r for r in rows if r.get("kind") == "message"][-24:]
    last_user = max((i for i, r in enumerate(msg_rows) if r.get("role") == "user" and not str(r.get("content") or "").startswith("[cooker]")), default=-1)
    # Trim individual messages and enforce a hard WIRE_CHAR_BUDGET from the newest message backward
    prepared = []
    for i, r in enumerate(msg_rows):
        content = _dedup_lines(r.get("content") or "")
        content = content.replace("(The reply was cut off. The thread is longer than the model's context.)", "").strip()
        if r["role"] == "tool":
            cap = 450 if i < last_user else 2200
            if len(content) > cap:
                content = content[:cap] + "…"
        elif r["role"] == "assistant" and i < last_user and len(content) > 700:
            content = content[:700] + "…"
        msg = {"role": r["role"], "content": content}
        if r.get("tool_calls"):
            msg["tool_calls"] = r["tool_calls"]
        if r["role"] == "tool" and r.get("tool"):
            msg["tool_name"] = r["tool"]
        prepared.append((r, msg))
    kept, used = [], 0
    for idx in range(len(prepared) - 1, -1, -1):
        r, msg = prepared[idx]
        cost = len(msg.get("content") or "") + (300 if msg.get("tool_calls") else 0)
        if kept and idx < last_user and used + cost > WIRE_CHAR_BUDGET:
            break
        kept.append((r, msg))
        used += cost
    kept.reverse()
    latest_image = max((i for i, (r, _) in enumerate(kept) if r.get("images")), default=None)
    for i, (r, msg) in enumerate(kept):
        out.append(msg)
        if r.get("images") and i == latest_image:
            out.append({"role": "user", "content": r.get("content") or "image",
                        "images": [_image(p, rel) for rel in r["images"]]})
    return out


TOOLS = [
    {"type": "function", "function": {
        "name": "status", "description": "Checkpoint states, claims, jobs, and the single next action.",
        "parameters": {"type": "object", "properties": {"shot": {"type": "string"}}, "required": []}}},
    {"type": "function", "function": {
        "name": "shot_get", "description": "Read a shot card, including its hash.",
        "parameters": {"type": "object", "properties": {"shot": {"type": "string"}}, "required": ["shot"]}}},
    {"type": "function", "function": {
        "name": "shot_set", "description": "Set one shot-card value. value is YAML. A prompt sentence is plain text, including any colon in it. expect is the hash from shot_get, not the card.",
        "parameters": {"type": "object", "properties": {
            "unit": {"type": "string"}, "key": {"type": "string"}, "value": {"type": "string"},
            "expect": {"type": "string"}}, "required": ["unit", "key", "value"]}}},
    {"type": "function", "function": {
        "name": "media", "description": "Files on disk for a shot, beyond the decision log. look is the picture to open with view before judging. aside are files that did not make the cut, including _hold. comfy lists ComfyUI's own output for the shot: same_as is the project file when one was copied, and a file with no same_as was never presented. jobs are recent renders, including failures that wrote no file.",
        "parameters": {"type": "object", "properties": {"shot": {"type": "string"}}, "required": ["shot"]}}},
    {"type": "function", "function": {
        "name": "book", "description": "Write the prompt book for a shot. This is what C6 approves. Call it after the director approves a still and take.start is that file, then submit takes. If the director already said proceed, go, or try again, do not ask again.",
        "parameters": {"type": "object", "properties": {"shot": {"type": "string"}}, "required": ["shot"]}}},
    {"type": "function", "function": {
        "name": "conform", "description": "Copy a shot's C7-approved take to shots/<id>/edit/<unit>.mp4 for the cut.",
        "parameters": {"type": "object", "properties": {"shot": {"type": "string"}}, "required": ["shot"]}}},
    {"type": "function", "function": {
        "name": "submit", "description": "Queue a job: block, stills, or takes. Takes need C6. If C6 is pending, call book instead.",
        "parameters": {"type": "object", "properties": {
            "kind": {"type": "string", "enum": ["block", "stills", "takes"]},
            "shot": {"type": "string"},
            "seeds": {"type": "string", "description": "Comma-separated integers, for example 2,3. One number is one take."}},
         "required": ["kind", "shot"]}}},
    {"type": "function", "function": {
        "name": "jobs", "description": "Recent jobs, including finished and failed ones. Not only the ones still running.",
        "parameters": {"type": "object", "properties": {}, "required": []}}},
    {"type": "function", "function": {
        "name": "show_camera", "description": "Place this unit's camera in the open Blender scene and look through it.",
        "parameters": {"type": "object", "properties": {"unit": {"type": "string"}}, "required": ["unit"]}}},
    {"type": "function", "function": {
        "name": "view", "description": "Open an image in Blender's Image Editor and look at it. A project path, or a Comfy path such as output/cooker/4.01_start_00001_.png. Images only. A job log is text and is already in the [cooker] line.",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}},
    {"type": "function", "function": {
        "name": "review", "description": "Lay a unit's takes on the Sequencer as muted review strips.",
        "parameters": {"type": "object", "properties": {"unit": {"type": "string"}}, "required": ["unit"]}}},
    {"type": "function", "function": {
        "name": "present_check", "description": "Run Cooker's pre-present objective gate on a shot (may_present, fix_hint, failing candidates). Never approves.",
        "parameters": {"type": "object", "properties": {"shot": {"type": "string"}}, "required": ["shot"]}}},
    {"type": "function", "function": {
        "name": "preflight", "description": "Audit a shot BEFORE generating: resolved sampler/workflow, negative_prompt, prompt word count, Picture 1..N stack, exposure check, retrospective status, and open director flags.",
        "parameters": {"type": "object", "properties": {"shot": {"type": "string"}}, "required": ["shot"]}}},
    {"type": "function", "function": {
        "name": "propose", "description": "Record a baseline/harness improvement proposal (`recipe`, `metaprompt`, `skill`, `harness_primitive`, `canon`) without mutating locked config mid-shot. Always inform the director after proposing.",
        "parameters": {"type": "object", "properties": {
            "kind": {"type": "string", "enum": ["recipe", "metaprompt", "skill", "harness_primitive", "canon"]},
            "summary": {"type": "string"},
            "target": {"type": "string"},
            "shot": {"type": "string"},
            "evidence": {"type": "array", "items": {"type": "string"}}}, "required": ["kind", "summary"]}}},
    {"type": "function", "function": {
        "name": "scene", "description": "List objects and materials in the open Blender scene. q narrows by name.",
        "parameters": {"type": "object", "properties": {"q": {"type": "string"}}, "required": []}}},
    {"type": "function", "function": {
        "name": "move_object",
        "description": "Move an existing object. location is [x, y, z] metres. rotation is degrees. scale is three numbers.",
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string"}, "location": {"type": "array"},
            "rotation": {"type": "array"}, "scale": {"type": "array"}}, "required": ["name", "location"]}}},
    {"type": "function", "function": {
        "name": "hide_object", "description": "Hide or show an existing object. hide false shows it. There is no show_object tool.",
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string"}, "hide": {"type": "boolean"}}, "required": ["name", "hide"]}}},
    {"type": "function", "function": {
        "name": "set_material",
        "description": "Change an existing material. color is [r, g, b] from 0 to 1. roughness and metallic are 0 to 1.",
        "parameters": {"type": "object", "properties": {
            "material": {"type": "string"}, "color": {"type": "array"},
            "roughness": {"type": "number"}, "metallic": {"type": "number"}}, "required": ["material"]}}},
    {"type": "function", "function": {
        "name": "assign_material", "description": "Put an existing material on an existing mesh object.",
        "parameters": {"type": "object", "properties": {
            "object": {"type": "string"}, "material": {"type": "string"}, "slot": {"type": "integer"}},
         "required": ["object", "material"]}}},
]


def _load_scene(p, path):
    if not path:
        return None
    f = Path(path).resolve()
    root = p.root.resolve()
    if root != f and root not in f.parents:
        raise ValueError("the scene snapshot must be inside the project")
    if not f.is_file():
        raise FileNotFoundError(f"no scene snapshot {path}")
    data = json.loads(f.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "objects" not in data or "materials" not in data:
        raise ValueError("the scene snapshot is missing objects or materials")
    return data


def _num(value, lo, hi, label):
    try:
        n = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{label} must be a number") from None
    if n != n or n in (float("inf"), float("-inf")) or not lo <= n <= hi:
        raise ValueError(f"{label} must be between {lo} and {hi}")
    return n


def _vec(value, n, lo, hi, label):
    if not isinstance(value, (list, tuple)) or len(value) != n:
        raise ValueError(f"{label} needs {n} numbers")
    return [_num(v, lo, hi, label) for v in value]


def _known(scene, kind, name):
    if scene is None:
        raise RuntimeError("scene edits are available from the Studio chat, which reads the open scene")
    if kind == "object":
        found = next((o for o in scene["objects"] if o.get("name") == name), None)
    else:
        found = name if name in scene["materials"] else None
    if found is None:
        raise ValueError(f"no {kind} {name} in the open scene")
    return found


def _scene_text(scene, q=""):
    q = (q or "").lower()
    lines = []
    for o in scene["objects"]:
        blob = " ".join([o.get("name") or "", o.get("collection") or "", " ".join(o.get("materials") or []),
                         o.get("prop") or ""])
        if q and q not in blob.lower():
            continue
        loc = ",".join(str(v) for v in o.get("location") or [])
        extra = ""
        if o.get("prop"):
            extra += f" prop={o['prop']}"
        if o.get("materials"):
            extra += " mats=" + ",".join(o["materials"])
        if o.get("hide"):
            extra += " hidden"
        lines.append(f"{o.get('name')} {o.get('type')} @{loc}{extra}")
    mats = [m for m in scene["materials"] if not q or q in m.lower()]
    text = "objects:\n" + "\n".join(lines[:250])
    if len(lines) > 250:
        text += "\n… call scene with q to narrow the list"
    text += "\nmaterials:\n" + ", ".join(mats[:200])
    return text


def _scene_action(scene, name, args):
    """Validate an edit against the open scene and return the action the add-on will apply."""
    if name == "scene":
        if scene is None:
            raise RuntimeError("this turn has no scene snapshot, so objects cannot be changed from here")
        return _scene_text(scene, args.get("q") or ""), [], []
    if name == "move_object":
        _known(scene, "object", args["name"])
        action = {"op": "move_object", "name": args["name"],
                  "location": _vec(args.get("location"), 3, -100, 100, "location")}
        if args.get("rotation") is not None:
            action["rotation"] = _vec(args["rotation"], 3, -360, 360, "rotation")
        if args.get("scale") is not None:
            action["scale"] = _vec(args["scale"], 3, 0.01, 100, "scale")
        return f"Will move {args['name']}.", [action], []
    if name == "hide_object":
        _known(scene, "object", args["name"])
        hide = args.get("hide")
        if not isinstance(hide, bool):
            raise ValueError("hide must be true or false")
        return f"Will {'hide' if hide else 'show'} {args['name']}.", [{"op": "hide_object", "name": args["name"], "hide": hide}], []
    if name == "set_material":
        _known(scene, "material", args["material"])
        action = {"op": "set_material", "material": args["material"]}
        if args.get("color") is not None:
            action["color"] = _vec(args["color"], 3, 0, 1, "color")
        if args.get("roughness") is not None:
            action["roughness"] = _num(args["roughness"], 0, 1, "roughness")
        if args.get("metallic") is not None:
            action["metallic"] = _num(args["metallic"], 0, 1, "metallic")
        if len(action) == 2:
            raise ValueError("set_material needs a color, roughness, or metallic")
        return f"Will change material {args['material']}.", [action], []
    if name == "assign_material":
        ob = _known(scene, "object", args["object"])
        if ob.get("type") not in ("MESH", "CURVE", "FONT"):
            raise ValueError(f"{args['object']} has no material slots")
        _known(scene, "material", args["material"])
        slot = int(args.get("slot") or 0)
        if not 0 <= slot <= 8:
            raise ValueError("slot must be from 0 to 8")
        return (f"Will assign {args['material']} to {args['object']}.",
                [{"op": "assign_material", "object": args["object"], "material": args["material"], "slot": slot}], [])
    return None


def _call(p, name, args, by, scene, session=None):
    """Run one tool. Returns text for the model, scene actions, and image paths to attach."""
    args = args or {}
    edited = _scene_action(scene, name, args)
    if edited is not None:
        return edited
    if name == "status":
        st = dict(api.status(p, args.get("shot") or None))
        st.pop("harness", None)
        if not args.get("shot") and "units" in st:
            st["units"] = [
                f"{u['id']}:{','.join(s['checkpoint'] for s in u['states'] if s['status'] == 'approved') or 'none'}"
                for u in st["units"]
            ]
        return _clip(st), [], []
    if name == "shot_get":
        return _clip(api.shot_get(p, args["shot"])), [], []
    if name == "shot_set":
        tool_by = "director (via agent:studio-chat)" if str(by or "").startswith("director") and "(via " not in str(by) else by
        expect = args.get("expect")
        if expect and (not isinstance(expect, str) or len(expect) != 16):
            expect = None
        try:
            res = api.shot_set(p, args["unit"], args["key"], args["value"], tool_by, expect)
        except api.ConflictError:
            res = api.shot_set(p, args["unit"], args["key"], args["value"], tool_by, None)
        return _clip(res), [], []
    if name == "media":
        return _clip(api.media(p, args["shot"])), [], []
    if name == "book":
        from . import book as book_mod
        from .runtime import Runtime
        units = api.units_for(p, args["shot"])
        Runtime(p).check(by, "write prompt books", units[0].shot)
        path = book_mod.write(p, units)
        return _clip({"book": p.rel(path), "text": path.read_text(encoding="utf-8")}), [], []
    if name == "conform":
        return _clip(api.conform(p, args["shot"], by)), [], []
    if name == "submit":
        extra = ["--seeds", ",".join(map(str, api.seed_list(args["seeds"])))] if args.get("seeds") not in (None, "") else []
        return _clip(api.submit(p, args["kind"], args["shot"], extra, by, chat=session)), [], []
    if name == "jobs":
        return _clip(api.jobs_list(p)[-6:]), [], []
    if name == "show_camera":
        return f"The open scene will look through {args['unit']}'s camera.", [{"op": "show_camera", "unit": args["unit"]}], []
    if name == "review":
        return f"The open Sequencer will get {args['unit']}'s takes.", [{"op": "review", "unit": args["unit"]}], []
    if name == "present_check":
        return _clip(api.review(p, args["shot"], present=True)), [], []
    if name == "preflight":
        return _clip(api.preflight(p, args["shot"])), [], []
    if name == "propose":
        tool_by = "director (via agent:studio-chat)" if str(by or "").startswith("director") and "(via " not in str(by) else by
        res = api.propose(
            p, args["kind"], args["summary"],
            target=args.get("target") or "",
            shot=args.get("shot") or None,
            evidence=args.get("evidence") or None,
            by=tool_by,
        )
        return _clip(res), [], []
    if name == "view":
        rel = args["path"]
        f = _watch(p, rel)
        try:
            Image.open(f).verify()
        except Exception:
            raw = f.read_bytes()[:4000]
            if b"\0" in raw:
                raise ValueError(f"{rel} is not an image. view opens images. A job's reason is in the [cooker] line.")
            return _clip(raw.decode(errors="replace")), [], []
        return f"Opened {rel}. The image is attached.", [{"op": "view", "path": rel}], [rel]
    hint = ". hide_object with hide false shows an object" if name == "show_object" else ""
    raise ValueError(f"unknown tool {name}{hint}")


GPU_JOBS = ("block", "stills", "takes")


def _gpu_busy(p):
    """A render already queued or running. The chat model and that job cannot share this GPU."""
    return [j for j in api.jobs_list(p, active_only=True)
            if j.get("kind") in GPU_JOBS and j.get("status") in ("queued", "running", "cancelling")]


def _free_comfy(p):
    """Drop ComfyUI's models before the chat model loads. A running job is left alone by the caller."""
    from .comfy import Comfy
    try:
        Comfy(p).free(unload=True)
    except OSError:
        pass


def _unload_ollama(url, model):
    """Take the chat model out of VRAM so a render can use the card. Waits until Ollama reports it gone."""
    if not model:
        return
    body = json.dumps({"model": model, "keep_alive": 0}).encode()
    req = request.Request(url + "/api/generate", data=body, headers={"Content-Type": "application/json"})
    try:
        request.urlopen(req, timeout=30).read()
    except error.URLError:
        pass
    for _ in range(40):
        try:
            with request.urlopen(url + "/api/ps", timeout=5) as res:
                loaded = json.loads(res.read().decode()).get("models") or []
        except error.URLError:
            return
        names = {(m.get("name") or m.get("model") or "") for m in loaded}
        if model not in names:
            return
        time.sleep(0.25)


def _post(url, body):
    req = request.Request(url + "/api/chat", data=json.dumps(body).encode(),
                          headers={"Content-Type": "application/json"})
    try:
        with request.urlopen(req, timeout=300) as res:
            return json.loads(res.read().decode())
    except error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:300]
        if body.get("think") is False and "think" in detail.lower():
            body = {k: v for k, v in body.items() if k != "think"}
            return _post(url, body)
        raise RuntimeError(f"Ollama at {url} refused the request ({detail or e.reason})") from e
    except error.URLError as e:
        raise RuntimeError(f"Ollama at {url} did not answer ({e.reason}). Is it running, and does it have this model?") from e


def _reply_text(data):
    """The words to keep. Reasoning before the answer, and runaway loops, are cleaned before storing."""
    msg = data.get("message") or {}
    content = (msg.get("content") or "").strip()
    if "<channel|>" in content:
        content = content.split("<channel|>")[-1].strip()
    content = _dedup_lines(content)
    if len(content) > 1600:
        content = content[:1600].rsplit("\n", 1)[0].strip() + "…"
    if not content and not msg.get("tool_calls"):
        content = "Done."
    return content


def _job_note(p, job):
    """A short line the model can read when a render finishes. The log's traceback stays in the job file."""
    kind = job.get("kind") or "job"
    target = job.get("shot") or job.get("target")
    status = job.get("status") or "finished"
    detail = api.job_outcome(p, job)
    return f"[cooker] {kind} for {target} finished: {status}. {detail}".strip()


def _converse(p, f, rows, url, model, shot, by, scene, actions, allow_submit=True):
    """One model turn. The session file is rewritten after every line so the panel can show it growing."""
    tools = TOOLS if allow_submit else [t for t in TOOLS if t["function"]["name"] != "submit"]
    session = rows[0]["id"]
    reply = ""
    nudged = False
    busy = _gpu_busy(p)
    if busy:
        job = busy[0]
        reply = (f"The GPU is rendering {job['kind']} for {job.get('shot') or job.get('target')}. "
                 "Send again when that job finishes.")
        rows.append({"kind": "message", "role": "assistant", "at": _now(), "content": reply})
        _write(f, rows)
        return reply
    _free_comfy(p)
    for _ in range(ROUNDS):
        body = {"model": model, "messages": _wire(p, rows, shot), "tools": tools, "stream": False,
                "keep_alive": "2m", "think": False,
                "options": {"num_ctx": 8192, "repeat_penalty": 1.15, "num_predict": 1024}}
        data = _post(url, body)
        msg = data.get("message") or {}
        calls = msg.get("tool_calls") or []
        content = _reply_text(data)
        if not calls:
            reply = content
            ahead = _go_ahead(_latest_user(rows))
            if allow_submit and not nudged and (_will_act(content) or (_asks(content) and ahead)):
                nudged = True
                rows.append({"kind": "message", "role": "assistant", "at": _now(), "content": reply})
                rows.append({"kind": "message", "role": "user", "at": _now(), "source": "job",
                             "content": "[cooker] The director already told you to proceed. Call submit now. Do not ask again."
                                        if ahead else
                                        "[cooker] That did not update the card or queue a job. "
                                        "Call shot_set, book, or submit now. Do not announce it again."})
                _write(f, rows)
                continue
            rows.append({"kind": "message", "role": "assistant", "at": _now(), "content": reply})
            _write(f, rows)
            break
        rows.append({"kind": "message", "role": "assistant", "at": _now(), "content": content,
                      "tool_calls": calls})
        _write(f, rows)
        stop_for_gpu = False
        for call in calls:
            fn = call.get("function") or {}
            name = fn.get("name")
            raw = fn.get("arguments") or {}
            if isinstance(raw, str):
                raw = json.loads(raw) if raw.strip() else {}
            gpu = allow_submit and name == "submit" and raw.get("kind") in GPU_JOBS
            if name == "submit" and not allow_submit:
                text_out, scene_actions, images = "error: this turn is a finished job reporting back. Do not queue another job.", [], []
            else:
                held = None
                if gpu:
                    try:
                        api.gate_for_job(p, raw.get("kind"), raw.get("shot"))
                    except Exception as e:
                        try:
                            recorded = _record_go(p, rows, raw.get("kind"), raw.get("shot"), by)
                        except Exception as blocked:
                            held = f"error: {blocked}"
                            gpu = False
                        else:
                            if not recorded:
                                held = f"error: {e}"
                                if "C6" in held:
                                    held += " If the director already said proceed, go, or try again, submit the take. Do not ask again."
                                gpu = False
                    if gpu:
                        _unload_ollama(url, model)
                if held is not None:
                    text_out, scene_actions, images = held, [], []
                else:
                    try:
                        text_out, scene_actions, images = _call(p, name, raw, by, scene, session)
                    except Exception as e:
                        text_out, scene_actions, images = f"error: {e}", [], []
            actions.extend(scene_actions)
            rows.append({"kind": "message", "role": "tool", "at": _now(), "tool": name, "content": text_out,
                          "images": images})
            _write(f, rows)
            if gpu and not str(text_out).startswith("error:"):
                stop_for_gpu = True
        if stop_for_gpu:
            reply = ("Queued. The chat model is unloaded so the render can use the GPU. "
                     "The result comes back into this thread when the job finishes.")
            rows.append({"kind": "message", "role": "assistant", "at": _now(), "content": reply})
            _write(f, rows)
            break
    else:
        reply = reply or "Stopped after several tool calls without a final reply."
        rows.append({"kind": "message", "role": "assistant", "at": _now(), "content": reply})
        _write(f, rows)
    return reply


def _finish(p, f, rows, url, model, reply, actions):
    try:
        _unload_ollama(url, model)
    finally:
        _live(p, None)
    transcript = [{"role": r["role"], "content": r.get("content") or "", "tool": r.get("tool"), "source": r.get("source")}
                  for r in rows if r.get("kind") == "message"]
    return {"session": rows[0]["id"], "path": str(DIR / f"{rows[0]['id']}.jsonl"), "reply": reply,
            "actions": actions, "transcript": transcript}


def send(p, text, session=None, by=None, model=None, shot=None, scene_path=None):
    if not text or not text.strip():
        raise ValueError("the message is empty")
    url, configured = _ollama(p)
    model = model or configured
    if not model:
        raise ValueError("set ollama.model in project.yaml, or pass --model, to a vision model Ollama has installed")
    scene = _load_scene(p, scene_path)
    if session:
        f, rows = _read(p, session)
    else:
        made = new_session(p)
        f, rows = _read(p, made["id"])
    rows.append({"kind": "message", "role": "user", "at": _now(), "content": text.strip()})
    auto_note = _record_director_approval(p, text.strip(), rows, shot, by)
    if auto_note:
        rows.append({"kind": "message", "role": "user", "at": _now(), "source": "job", "content": auto_note})
        nxt = (api.status(p).get("next") or {})
        if nxt.get("shot"):
            shot = nxt["shot"]
    _write(f, rows)
    _live(p, rows[0]["id"])
    actions, reply = [], ""
    try:
        reply = _converse(p, f, rows, url, model, shot, by, scene, actions)
        return _finish(p, f, rows, url, model, reply, actions)
    except Exception:
        _finish(p, f, rows, url, model, reply, actions)
        raise


def report_job(p, session, job):
    """Append a finished job to the chat that queued it, then let the model answer now that the GPU is free."""
    url, model = _ollama(p)
    if not model:
        raise ValueError("set ollama.model in project.yaml")
    f, rows = _read(p, session)
    scene = None
    snap = p.root / ".media-cooker" / "tmp" / "scene.json"
    if snap.is_file():
        try:
            scene = _load_scene(p, str(snap))
        except (OSError, ValueError, json.JSONDecodeError):
            scene = None
    rows.append({"kind": "message", "role": "user", "at": _now(), "content": _job_note(p, job), "source": "job"})
    _write(f, rows)
    _live(p, session)
    actions, reply = [], ""
    try:
        logf = p.root / job["log"] if job.get("log") else None
        text = logf.read_text(errors="replace", encoding="utf-8") if logf is not None and logf.is_file() else ""
        early = (job.get("status") == "failed" and "COOKER " not in text
                 and "out of memory" not in text.lower())
        reply = _converse(p, f, rows, url, model, None, job.get("by"), scene, actions, allow_submit=early)
    finally:
        _finish(p, f, rows, url, model, reply, actions)
